"""repository：SQLite の実装とインメモリの実装に同じテストを掛け、振る舞いをそろえる。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.operations import SqliteOperations, insert_user
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore, insert_token
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.domain.access import Identity, hash_token
from envmgr.domain.outages import Outage
from envmgr.domain.reports import ReportKind
from envmgr.domain.schedules import RunResult
from envmgr.services.ports import (
    BatchStore,
    NotificationStore,
    OperationStore,
    ReportStore,
    Repository,
    ScheduleStore,
    TokenStore,
)
from envmgr.services.records import (
    DroppedTotal,
    HoldRecord,
    NotificationRecord,
    ReportRecord,
    ScheduleRecord,
    TokenRecord,
    UserRecord,
)
from envmgr.services.writer import DbWriter
from tests.helpers import T0, virtual_clock
from tests.memory import MemoryRepository
from tests.records import (
    CPP,
    GW,
    WET,
    at,
    make_actuator,
    make_device,
    make_event,
    make_reading,
    make_request,
    make_skew,
    pulse,
    window,
)


class Pair(Protocol):
    store: BatchStore
    repository: Repository


class _Pair:
    def __init__(self, store: BatchStore, repository: Repository) -> None:
        self.store, self.repository = store, repository


@pytest.fixture(params=["sqlite", "memory"])
def db(request: pytest.FixtureRequest, store: SqliteStore, repository: SqliteRepository) -> Pair:
    if request.param == "sqlite":
        return _Pair(store, repository)
    memory = MemoryRepository()
    return _Pair(memory, memory)


def test_time_conversion_is_exact() -> None:
    value = datetime(2026, 12, 12, 12, 0, 0, 123_999, tzinfo=timezone(timedelta(hours=9)))
    assert to_ms(value) == 1_797_044_400_123  # ミリ秒未満は切り捨て
    assert from_ms(to_ms(value)) == datetime.fromisoformat("2026-12-12T03:00:00.123+00:00")
    assert to_ms(None) is None and from_ms(None) is None
    with pytest.raises(ValueError, match="naive"):
        to_ms(datetime(2026, 12, 12))


async def test_first_reading_wins_on_the_same_key(db: Pair) -> None:
    """同じ (機器, チャネル, 時刻) は先着を残し、件数を返す。"""
    duplicates = await db.store.write_batch(
        [make_reading(value=1.0), make_reading(value=2.0), make_reading(at(1), 3.0)]
    )
    assert duplicates == 1
    assert await db.store.write_batch([make_reading(value=4.0)]) == 1
    points = await db.repository.raw_points(CPP, "temp_air", T0, at(10))
    assert [(p.ts, p.value) for p in points] == [(T0, 1.0), (at(1), 3.0)]


async def test_late_reading_is_stored_but_not_latest(db: Pair) -> None:
    newest = make_reading(at(60), 5.0)
    late = make_reading(T0, 9.0, received_at=at(60), late=True)
    await db.store.write_batch([newest, late])
    await db.store.write_batch([replace(late, ts=at(1))])
    assert [r.value for r in await db.repository.latest_readings()] == [5.0]
    assert len(await db.repository.raw_points(CPP, "temp_air", T0, at(61))) == 3


async def test_reading_fields_round_trip(db: Pair) -> None:
    row = make_reading(quality="suspect", orig_ts=at(-600), received_at=at(2), boot_id="ffffffff")
    await db.store.write_batch([row])
    (point,) = await db.repository.raw_points(CPP, "temp_air", T0, at(1))
    assert (point.quality, point.orig_ts) == ("suspect", at(-600))
    assert await db.repository.latest_readings() == [replace(row, orig_ts=None)]


async def test_actuators_and_devices_keep_the_newest(db: Pair) -> None:
    await db.store.write_batch([make_actuator(level=1), make_actuator(at(1), 2, owner="rule")])
    await db.store.write_batch([make_actuator(at(2), 3)])
    assert await db.repository.latest_actuators() == [make_actuator(at(2), 3)]

    # state を受けていない機器も、電文を受けたら status なしで載る
    (device,) = await db.repository.devices()
    assert (device.status, device.last_seen_at, device.channels) == (None, at(2), [])
    await db.store.write_batch([make_device(at(3)), make_reading(at(4))])
    assert await db.repository.devices() == [replace(make_device(at(3)), last_seen_at=at(4))]
    await db.store.write_batch([make_device(at(5), "offline")])
    assert await db.repository.devices() == [make_device(at(5), "offline")]


async def test_events_are_unique_by_msg_id_and_paged(db: Pair) -> None:
    full = make_event(
        at(1),
        "e2",
        severity="warning",
        code="THRESHOLD_HIGH",
        detail={"limit": 30},
        message="高い",
        channel="temp_air",
        value=31.5,
        orig_ts=at(-600),
    )
    others = [make_event(T0, "e1"), make_event(at(1), "e3", device_id=GW)]
    await db.store.write_batch([full, *others, replace(full, code="BOOT")])
    await db.store.write_batch([full])

    async def ids(**query: object) -> list[str]:
        return [e.msg_id for e in await db.repository.events(limit=10, **query)]  # type: ignore[arg-type]

    assert await ids() == ["e3", "e2", "e1"]
    assert await ids(before=(at(1), "e3")) == ["e2", "e1"]
    assert await ids(device_id=GW) == ["e3"]
    assert await ids(severity="warning") == ["e2"]
    assert await ids(start=T0, end=at(1)) == ["e1"]
    assert await db.repository.events(limit=1, device_id=CPP) == [full]


async def test_last_clock_skew_per_device(db: Pair) -> None:
    await db.store.write_batch([make_skew(), make_skew(at(3600)), make_skew(at(1), GW)])
    assert await db.repository.last_clock_skews() == [make_skew(at(1), GW), make_skew(at(3600))]


async def test_summary_excludes_fault(db: Pair) -> None:
    rows = [make_reading(at(i), v) for i, v in enumerate((1.0, 2.0, 6.0))]
    await db.store.write_batch([*rows, make_reading(at(3), 999.0, quality="fault")])
    summary = await db.repository.summarize(CPP, "temp_air", T0, at(60), "raw")
    assert (summary.count, summary.mean, summary.min, summary.max) == (3, 3.0, 1.0, 6.0)
    assert summary.fault_count == 1
    assert summary.stddev == pytest.approx((14 / 3) ** 0.5)
    nothing = await db.repository.summarize(CPP, "temp_air", at(60), at(61), "raw")
    assert (nothing.count, nothing.mean, nothing.stddev, nothing.min) == (0, None, None, None)


async def test_upstream_lost_is_grouped_until_restored(db: Pair) -> None:
    """UPSTREAM_LOST は保存はそのまま、問い合わせで次の RESTORED までを1回にまとめる（#54）。"""
    rows = [
        (0, GW, "UPSTREAM_RESTORED"),  # 対になる LOST がない
        (10, GW, "UPSTREAM_LOST"),
        (20, GW, "UPSTREAM_LOST"),
        (25, CPP, "UPSTREAM_LOST"),
        (30, GW, "UPSTREAM_RESTORED"),
        (40, GW, "UPSTREAM_LOST"),
        (50, GW, "BOOT"),
    ]
    await db.store.write_batch(
        [make_event(at(s), f"e{s}", device_id=d, code=c, seq=s) for s, d, c in rows]
    )
    assert len(await db.repository.events(limit=100)) == len(rows)
    gw = [Outage(GW, at(10), at(30), 2), Outage(GW, at(40))]
    assert await db.repository.upstream_outages(T0, at(60), GW) == gw
    both = [gw[0], Outage(CPP, at(25)), gw[1]]
    assert await db.repository.upstream_outages(T0, at(60)) == both


async def test_dropped_counts_are_summed_by_source(db: Pair) -> None:
    """count は前回からの増分なので、発行元と source ごとに足す。未知の source も残す（#69）。"""
    rows = [
        (1, GW, {"source": "history", "count": 5}),
        (2, GW, {"source": "history", "count": 2}),  # 前より小さくても上書きでなく足す
        (3, GW, {"source": "inbound", "count": 4}),
        (4, GW, {"source": "new_place", "count": 1}),
        (5, CPP, {"source": "history", "count": 10}),
        (6, GW, {"dropped": 99}),  # v0.2.8 までの、形の違う行
        (7, GW, None),
        (100, GW, {"source": "history", "count": 1000}),  # 期間の外
    ]
    events = [
        make_event(at(s), f"e{s}", device_id=device, code="DATA_DROPPED", detail=detail)
        for s, device, detail in rows
    ]
    other = make_event(at(8), "x", device_id=GW, code="OTHER", detail=rows[0][2])
    await db.store.write_batch([*events, other])
    gateway = [
        DroppedTotal(GW, "history", 7, at(2)),
        DroppedTotal(GW, "inbound", 4, at(3)),
        DroppedTotal(GW, "new_place", 1, at(4)),
    ]
    assert await db.repository.dropped_totals(T0, at(100), GW) == gateway
    everyone = [*gateway, DroppedTotal(CPP, "history", 10, at(5))]
    assert await db.repository.dropped_totals(T0, at(100)) == everyone


async def test_token_is_stored_as_a_hash(
    store: SqliteStore, repository: SqliteRepository, read_engine: AsyncEngine
) -> None:
    hashed = hash_token("app04_plain")
    await store.transaction(lambda conn: insert_token(conn, "手元", "operator", hashed, T0))
    assert await repository.token(hashed) == Identity("token", "手元", "operator")
    assert await repository.token(hash_token("other")) is None
    async with read_engine.connect() as conn:
        (row,) = (await conn.execute(text("SELECT * FROM api_tokens"))).mappings().all()
    assert "app04_plain" not in str(dict(row))
    assert len(str(row["token_hash"])) == 64


async def test_failed_batch_leaves_nothing(
    store: SqliteStore, repository: SqliteRepository
) -> None:
    """1つのバッチは1トランザクション：途中で失敗したら全体を戻す。"""
    broken = make_event(severity=None)  # NOT NULL に反する
    with pytest.raises(Exception, match="NOT NULL"):
        await store.write_batch([make_reading(), broken])
    assert await repository.raw_points(CPP, "temp_air", T0, at(1)) == []
    assert await repository.latest_readings() == []


# ---------------------------------------------------------------- 要求・保持・ユーザー


class Writes(OperationStore, ScheduleStore, NotificationStore, ReportStore, TokenStore, Protocol):
    """SqliteOperations と MemoryRepository が持つ書き込みのすべて。"""


@dataclass
class Operations:
    write: Writes
    read: Repository


@pytest.fixture(params=["sqlite", "memory"])
async def ops(
    request: pytest.FixtureRequest, store: SqliteStore, repository: SqliteRepository
) -> AsyncIterator[Operations]:
    if request.param == "memory":
        memory = MemoryRepository()
        yield Operations(memory, memory)
        return
    writer = DbWriter(store, virtual_clock())
    writer.start()
    yield Operations(SqliteOperations(writer), repository)
    await writer.stop()


async def test_request_round_trip_and_progress(ops: Operations) -> None:
    record = make_request(hold_id=None, schedule_id=3, planned_at=at(-1))
    await ops.write.add_request(record)
    assert await ops.read.request("r1") == record
    assert await ops.read.request("none") is None
    done = replace(
        record,
        status="done",
        cmd_id="c1",
        attempts=2,
        first_sent_at=at(1),
        last_sent_at=at(3),
        accepted_at=at(4),
        finished_at=at(5),
        limited=True,
        applied={"level": 800},
    )
    await ops.write.save_request(done)
    assert await ops.read.request("r1") == done
    plain = replace(done, limited=False, applied=None)
    await ops.write.save_request(plain)
    assert await ops.read.request("r1") == plain


async def test_requests_are_paged_newest_first(ops: Operations) -> None:
    for request_id, seconds in (("a", 0), ("b", 1), ("c", 1), ("d", 2)):
        await ops.write.add_request(make_request(at(seconds), request_id))
    first = await ops.read.requests(limit=2)
    assert [r.request_id for r in first] == ["d", "c"]
    rest = await ops.read.requests(before=(at(1), "c"), limit=10)
    assert [r.request_id for r in rest] == ["b", "a"]


async def test_late_result_is_kept_only_for_our_own_failures(ops: Operations) -> None:
    """後から届いた結果は、作品04が応答なしで failed にした要求にだけ書き足す。"""
    ours = make_request(request_id="ours", status="failed", detail="no_response")
    theirs = make_request(request_id="theirs", status="failed", reason="target_offline")
    for record in (ours, theirs, make_request(request_id="done", status="done")):
        await ops.write.add_request(record)
        await ops.write.note_late_result(record.request_id, "done")
    await ops.write.note_late_result("none", "done")
    await ops.write.save_request(ours)  # 経過を書き直しても late_status は残る
    late = {r.request_id: r.late_status for r in await ops.read.requests(limit=10)}
    assert late == {"ours": "done", "theirs": None, "done": None}


async def test_restart_ends_what_was_unfinished(ops: Operations) -> None:
    finished = make_request(request_id="x", status="done", finished_at=at(1))
    for record in (
        make_request(request_id="p"),
        make_request(request_id="a", status="accepted"),
        finished,
    ):
        await ops.write.add_request(record)
    first = await _add_hold(ops, 0)
    second = await _add_hold(ops, 1)
    await ops.write.end_hold(first.id, "released", at(2))
    assert await ops.write.fail_unfinished_requests(at(9)) == 2
    assert await ops.write.end_active_holds(at(9)) == 1

    for request_id in ("p", "a"):
        row = await ops.read.request(request_id)
        assert row is not None
        assert (row.status, row.reason, row.detail, row.finished_at) == (
            "failed",
            "gateway_timeout",
            "restarted",
            at(9),
        )
    assert await ops.read.request("x") == finished
    ended = replace(second, status="ended", end_reason="restarted", ended_at=at(9))
    assert await ops.read.hold(second.id) == ended


async def _add_hold(ops: Operations, seconds: float) -> HoldRecord:
    return await ops.write.add_hold(
        target=CPP,
        actuator_id="pump",
        level=500,
        lease_s=60,
        started_at=at(seconds),
        until=at(900),
        created_by="user:io",
    )


async def test_holds_end_once_and_are_paged(ops: Operations) -> None:
    holds = [await _add_hold(ops, s) for s in (0, 1, 1)]
    assert await ops.read.hold(holds[0].id) == holds[0]
    assert await ops.read.hold(99) is None
    await ops.write.end_hold(holds[1].id, "expired", at(5))
    await ops.write.end_hold(holds[1].id, "released", at(6))  # 2回目は変えない
    (ended,) = await ops.read.holds(status="ended", limit=10)
    assert (ended.end_reason, ended.ended_at) == ("expired", at(5))
    assert await ops.read.holds(status="active", limit=10) == [holds[2], holds[0]]
    assert await ops.read.holds(before=(at(1), holds[2].id), limit=10) == [ended, holds[0]]
    assert len(await ops.read.holds(limit=1)) == 1


async def test_schedules(ops: Operations) -> None:
    first = await ops.write.add_schedule(pulse(skip_if=(WET,)), T0)
    second = await ops.write.add_schedule(window(enabled=False), T0)
    assert await ops.read.schedules() == [first, second]
    edited = ScheduleRecord(first.id, window("00:00", "23:59", ("mon", "sun")), at(5))
    await ops.write.save_schedule(edited)
    assert await ops.read.schedule(first.id) == edited
    await ops.write.delete_schedule(second.id)
    assert await ops.read.schedule(second.id) is None
    third = await ops.write.add_schedule(pulse(), T0)
    assert third.id > second.id  # request_id のもとになるので、消した ID は使い回さない


async def test_schedule_runs_are_unique_per_occurrence(ops: Operations) -> None:
    action = window().action
    run = await ops.write.add_run(
        schedule_id=1,
        planned_at=at(60),
        action=action,
        result="sent",
        request_id="r",
        ends_at=at(180),
    )
    assert run is not None
    again = await ops.write.add_run(
        schedule_id=1, planned_at=at(60), action=pulse().action, result="skipped", detail="missed"
    )
    assert again is None
    other = await ops.write.add_run(
        schedule_id=2, planned_at=at(60), action=action, result="skipped", detail="missed"
    )
    later = await ops.write.add_run(schedule_id=1, planned_at=at(90), action=action, result="sent")
    assert other is not None and later is not None
    assert await ops.read.open_schedule_runs() == [run]
    assert await ops.read.last_covered() == {1: at(180), 2: at(60)}

    assert await ops.write.add_renewal(run.id, at(80), "a") is True
    assert await ops.write.add_renewal(run.id, at(80), "a") is False
    results: tuple[tuple[int, RunResult], ...] = ((100, "rejected"), (120, "failed"), (140, "done"))
    for seconds, result in results:
        assert await ops.write.add_renewal(run.id, at(seconds), "a")
        await ops.write.set_renewal_result(run.id, at(seconds), result)
    await ops.write.set_run_result(run.id, "rejected", "lower_priority")
    await ops.write.end_run(run.id, at(170))
    assert await ops.read.last_covered() == {1: at(170), 2: at(60)}  # 途中で止めた window
    await ops.write.end_run(run.id, at(181))
    assert await ops.read.last_covered() == {1: at(180), 2: at(60)}
    assert await ops.read.open_schedule_runs() == []
    expected = replace(
        run,
        result="rejected",
        detail="lower_priority",
        ended_at=at(181),
        renewals=4,
        renewals_failed=2,
    )
    assert await ops.read.schedule_runs(1, limit=10) == [later, expected]
    assert await ops.read.schedule_runs(1, limit=1) == [later]
    assert await ops.read.schedule_runs(1, before=(at(90), later.id), limit=10) == [expected]

    await ops.write.fail_unfinished_runs()
    (unfinished, kept) = await ops.read.schedule_runs(1, limit=10)
    assert (unfinished.result, unfinished.detail) == ("failed", "restarted")
    assert kept == replace(expected, renewals_failed=3)
    await ops.write.skip_run(later.id, "skip_if", at(91))
    (skipped, _) = await ops.read.schedule_runs(1, limit=10)
    assert (skipped.result, skipped.detail, skipped.request_id) == ("skipped", "skip_if", None)


async def test_user(store: SqliteStore, repository: SqliteRepository) -> None:
    await store.transaction(lambda c: insert_user(c, "io", "admin", "hash", T0))
    assert await repository.user("io") == UserRecord("io", "admin", "hash")
    assert await repository.user("IO") is None
    with pytest.raises(IntegrityError):
        await store.transaction(lambda c: insert_user(c, "io", "viewer", "hash", T0))


async def test_events_can_leave_out_codes(db: Pair) -> None:
    rows = [make_event(at(i), f"e{i}", code=c) for i, c in enumerate(("BOOT", "A", "B"))]
    await db.store.write_batch(rows)
    found = await db.repository.events(exclude_codes=("A", "B"), limit=2)
    assert [e.code for e in found] == ["BOOT"]


# ---------------------------------------------------------------- 通知・レポート・トークン（P5）


def make_notification(**changes: Any) -> NotificationRecord:
    fields: dict[str, Any] = {
        "id": None,
        "channel": "discord",
        "dedupe_key": "event:a:X",
        "kind": "alert",
        "title": "題名",
        "body": "本文",
        "created_at": T0,
    }
    return NotificationRecord(**{**fields, **changes})


async def test_notifications(ops: Operations) -> None:
    rows = [
        make_notification(),
        make_notification(channel="email"),
        make_notification(kind="recovery", created_at=at(1)),
        make_notification(created_at=at(2), status="off"),
        make_notification(dedupe_key="test:discord", kind="test", created_at=at(3)),
    ]
    assert await ops.write.add_notifications(rows) == [1, 2, 3, 4, 5]
    saved = [replace(r, id=i) for i, r in enumerate(rows, 1)]
    page = await ops.read.notifications(limit=2)
    assert page == [saved[4], saved[3]]
    assert await ops.read.notifications(before=(T0, 2), limit=5) == [saved[0]]
    # 抑制と復旧の判断に使うのは、キー・送り先・種類ごとの最後の1件
    assert await ops.read.last_notifications() == saved[1:4]
    sent = replace(saved[0], status="sent", attempts=2, sent_at=at(9))
    await ops.write.save_notification(sent)
    assert await ops.read.notifications(before=(T0, 2), limit=5) == [sent]
    assert await ops.read.pending_notifications() == [saved[1], saved[2], saved[4]]


async def test_reports(ops: Operations) -> None:
    async def save(kind: ReportKind, start: int, end: int, path: str, at_s: int) -> ReportRecord:
        return await ops.write.save_report(
            kind=kind,
            period_start=at(start),
            period_end=at(end),
            path=path,
            created_at=at(at_s),
        )

    daily = await save("daily", 0, 10, "a", 11)
    weekly = await save("weekly", 0, 20, "b", 21)
    assert daily == ReportRecord(1, "daily", T0, at(10), "a", at(11))
    assert await ops.read.reports(limit=10) == [weekly, daily]
    assert await ops.read.reports(before=(at(20), weekly.id), limit=10) == [daily]
    # 作り直しても番号は変わらない
    again = await save("daily", 0, 10, "c", 30)
    assert again == replace(daily, path="c", created_at=at(30))
    assert await ops.read.report(daily.id) == again
    assert await ops.read.report(99) is None


async def test_tokens_are_listed_and_revoked(ops: Operations) -> None:
    hashed = hash_token("plain")
    await ops.write.add_token("端末", "operator", hashed, T0)
    await ops.write.add_token("端末2", "viewer", hash_token("plain2"), at(1))
    assert await ops.read.tokens() == [
        TokenRecord(1, "端末", "operator", T0),
        TokenRecord(2, "端末2", "viewer", at(1)),
    ]
    await ops.write.delete_token(1)
    await ops.write.delete_token(99)
    assert [t.id for t in await ops.read.tokens()] == [2]
    assert await ops.read.token(hashed) is None
