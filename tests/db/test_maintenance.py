"""集約と保持（詳細設計 第5章「集約と保持」）。APScheduler を通さず、時刻を渡して直接呼ぶ。"""

from __future__ import annotations

import asyncio
import math
import shutil
import statistics
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st
from iotspec.profile import PROFILE_DIR
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.engine import reader_engine, writer_engine
from envmgr.adapters.db.maintenance import (
    aggregate_1h,
    aggregate_1m,
    delete_expired,
    expire_targets,
    series_of,
)
from envmgr.adapters.db.models import Base
from envmgr.adapters.db.operations import (
    _add_hold,
    _add_renewal,
    _add_request,
    _add_run,
)
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.adapters.db.time import to_ms
from envmgr.adapters.profiles import ProfileStore
from envmgr.services.maintenance import Maintenance
from envmgr.services.records import BucketPoint
from envmgr.services.registry import DeviceRegistry
from envmgr.services.writer import DbWriter
from tests.helpers import T0, FakeLink, virtual_clock
from tests.records import CPP, GW, at, make_event, make_hold, make_reading, make_request, make_skew

JST = ZoneInfo("Asia/Tokyo")
MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


@pytest.fixture
async def maintenance(store: SqliteStore) -> AsyncIterator[Maintenance]:
    clock = virtual_clock()
    writer = DbWriter(store, clock)
    writer.start()
    yield Maintenance(writer, DeviceRegistry(ProfileStore(PROFILE_DIR)), clock, JST, FakeLink())
    await writer.stop()


async def minutes(
    repository: SqliteRepository, start: datetime, end: datetime
) -> list[BucketPoint]:
    return await repository.bucket_points(CPP, "temp_air", start, end, "1m")


# ---------------------------------------------------------------- 集約の正しさ

_values = st.floats(-1000, 1000, allow_nan=False).map(lambda v: round(v, 3))
_rows = st.lists(
    st.tuples(
        st.integers(0, 3 * 3600 * 1000 - 1), _values, st.sampled_from(["good", "suspect", "fault"])
    ),
    min_size=1,
    max_size=60,
    unique_by=lambda row: row[0],
)


@hypothesis_settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(rows=_rows)
def test_aggregates_match_raw(migrated_template: Path, rows: list[tuple[int, float, str]]) -> None:
    """任意の列で、1m・1h の集約から出した統計が raw から直接求めた値と一致する。"""

    async def run() -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(shutil.copy(migrated_template, directory))
            write, read = writer_engine(path), reader_engine(path)
            try:
                store, repository = SqliteStore(write), SqliteRepository(read)
                await store.write_batch(
                    [make_reading(at(ms / 1000), v, quality=q) for ms, v, q in rows]
                )
                end = T0 + 3 * HOUR
                await store.transaction(lambda conn: aggregate_1m(conn, T0, end))
                await store.transaction(lambda conn: aggregate_1h(conn, T0, end))
                good = [v for _, v, q in rows if q != "fault"]
                for resolution in ("raw", "1m", "1h"):
                    s = await repository.summarize(CPP, "temp_air", T0, end, resolution)
                    assert s.count == len(good)
                    assert s.fault_count == len(rows) - len(good)
                    if not good:
                        assert (s.mean, s.stddev, s.min, s.max) == (None, None, None, None)
                        continue
                    assert s.mean == pytest.approx(statistics.fmean(good), abs=1e-6)
                    assert s.stddev is not None
                    # sumsq/count − 平均² の桁落ちがあるので、分散で比べる
                    assert s.stddev**2 == pytest.approx(statistics.pvariance(good), abs=1e-6)
                    assert (s.min, s.max) == (min(good), max(good))
            finally:
                await write.dispose()
                await read.dispose()

    asyncio.run(run())


async def test_fault_is_not_in_count(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    rows = [(0, 10.0, "good"), (1, 14.0, "suspect"), (2, 500.0, "fault"), (60, 500.0, "fault")]
    await store.write_batch([make_reading(at(s), v, quality=q) for s, v, q in rows])
    await maintenance.aggregate_minutes(at(125))
    assert await minutes(repository, T0, at(600)) == [
        BucketPoint(T0, 2, 24.0, 10.0, 14.0, 1),
        BucketPoint(at(60), 0, 0.0, None, None, 1),  # fault だけの区間
    ]


async def test_late_arrival_within_ten_minutes_is_picked_up(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    await store.write_batch([make_reading(T0, 1.0)])
    await maintenance.aggregate_minutes(at(65))
    assert [p.count for p in await minutes(repository, T0, at(60))] == [1]

    # 12:00 の分の値が遅れて届く。12:10:05 の集約（12:00〜12:10）が最後に拾える
    await store.write_batch([make_reading(at(30), 3.0, late=True)])
    await maintenance.aggregate_minutes(at(605))
    assert [(p.count, p.mean) for p in await minutes(repository, T0, at(60))] == [(2, 2.0)]

    # さらに1分後の集約の対象（12:01〜12:11）からは外れる
    await store.write_batch([make_reading(at(40), 100.0, late=True)])
    await maintenance.aggregate_minutes(at(665))
    assert [p.count for p in await minutes(repository, T0, at(60))] == [2]


async def test_current_minute_and_hour_are_left_for_the_next_run(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    await store.write_batch([make_reading(at(s), 1.0) for s in (0, 60, 3600)])
    await maintenance.aggregate_minutes(at(65))
    assert [p.ts for p in await minutes(repository, T0, at(7200))] == [T0]
    await maintenance.aggregate_minutes(at(3665))
    await maintenance.aggregate_hours(at(3600 + 300))
    points = await repository.bucket_points(CPP, "temp_air", T0, at(7200), "1h")
    assert [p.ts for p in points] == [T0]


async def test_running_twice_changes_nothing(
    store: SqliteStore, write_engine: AsyncEngine, maintenance: Maintenance
) -> None:
    await store.write_batch(
        [
            make_reading(at(i * 7), math.sin(i), channel, device_id=device)
            for i in range(300)
            for device in (CPP, GW)
            for channel in ("temp_air", "soil")
        ]
    )

    async def dump() -> list[list[tuple[object, ...]]]:
        async with write_engine.connect() as conn:
            return [
                [tuple(r) for r in await conn.execute(text(f"SELECT * FROM {table}"))]
                for table in ("readings_1m", "readings_1h")
            ]

    for _ in range(2):
        for minute in range(1, 40):
            await maintenance.aggregate_minutes(T0 + minute * MINUTE)
        await maintenance.aggregate_hours(T0 + HOUR)
    first = await dump()
    assert [len(t) for t in first] == [35 * 4, 4]
    await maintenance.aggregate_minutes(T0 + 35 * MINUTE)
    await maintenance.aggregate_hours(T0 + HOUR)
    assert await dump() == first


async def test_jst_and_utc_day_boundaries(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    """JST の0時（UTC 15時）と UTC の0時（JST 9時）のどちらをまたいでも、日の統計が正しい。"""
    for midnight in (
        datetime(2026, 12, 13, tzinfo=JST),  # UTC では 12-12 の 15時
        datetime(2026, 12, 13, tzinfo=UTC),
    ):
        around = [(-1, 1.0), (0, 10.0), (1, 20.0)]  # 境界の1ミリ秒前・ちょうど・1ミリ秒後
        await store.write_batch(
            [make_reading(midnight + timedelta(milliseconds=ms), v) for ms, v in around]
        )
        await maintenance.aggregate_minutes(midnight + MINUTE)
        await maintenance.aggregate_hours(midnight + HOUR)
        for resolution in ("1m", "1h"):
            before = await repository.summarize(
                CPP, "temp_air", midnight - HOUR, midnight, resolution
            )
            after = await repository.summarize(
                CPP, "temp_air", midnight, midnight + HOUR, resolution
            )
            assert (before.count, before.mean) == (1, 1.0)
            assert (after.count, after.mean) == (2, 15.0)
    day = datetime(2026, 12, 13, tzinfo=JST)
    whole = await repository.summarize(CPP, "temp_air", day, day + DAY, "1h")
    assert whole.count == 5  # JST の 12-13：JST 0時の2件と、UTC 0時（JST 9時）の3件


# ---------------------------------------------------------------- 起動時の集計し直し（OQ-7）


async def test_catch_up_fills_what_a_stop_left_out(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    """停止の直前の raw は、10分（1h は2時間）を超えて止まると、いつもの集約では拾えない。"""
    rows = [make_reading(at(i * 30), float(i % 7)) for i in range(2 * 60 * 3)]  # 3時間分
    last_minute, stopped = T0 + timedelta(hours=2, minutes=50), T0 + 3 * HOUR
    await store.write_batch(rows[: 2 * 170])
    for minute in range(10, 171, 10):
        await maintenance.aggregate_minutes(T0 + minute * MINUTE)
    for hour in (1, 2):
        await maintenance.aggregate_hours(T0 + hour * HOUR)
    await store.write_batch(rows[2 * 170 :])  # 最後の集約のあと、止まるまでに受けた値

    restarted = stopped + 5 * HOUR
    await maintenance.aggregate_minutes(restarted)
    await maintenance.aggregate_hours(restarted)
    missing = await repository.summarize(CPP, "temp_air", last_minute, stopped, "1m")
    assert missing.count == 0  # いつもの集約だけでは欠けたまま

    await maintenance.catch_up(restarted)
    raw = await repository.summarize(CPP, "temp_air", T0, restarted, "raw")
    assert raw.count == len(rows)
    for resolution in ("1m", "1h"):
        assert await repository.summarize(CPP, "temp_air", T0, restarted, resolution) == raw


async def test_catch_up_leaves_buckets_older_than_raw(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    """raw の保持期間（7日）より前の区間は、raw が一部しか残っていなくても作り直さない。"""
    now = T0 + timedelta(seconds=30)
    edge = T0 - 7 * DAY  # この分の途中（30秒目）が、ちょうど7日前
    await store.write_batch([make_reading(edge + timedelta(seconds=i)) for i in (0, 20, 40, 60)])
    await maintenance.aggregate_minutes(edge + MINUTE)
    await store.transaction(lambda conn: delete_expired(conn, "readings_raw", now))
    await maintenance.catch_up(now)
    points = await minutes(repository, edge - DAY, now)
    # 最初の分の raw は1件しか残っていないが、集約の3件はそのまま
    assert [(p.ts, p.count) for p in points] == [(edge, 3), (edge + MINUTE, 1)]


async def test_catch_up_on_an_empty_db_and_without_buckets(
    store: SqliteStore, repository: SqliteRepository, maintenance: Maintenance
) -> None:
    await maintenance.catch_up(T0)
    assert await minutes(repository, T0 - 30 * DAY, T0) == []

    old = [make_reading(T0 - 6 * DAY + i * HOUR, 1.0) for i in range(72)]
    await store.write_batch(old)
    await maintenance.catch_up(T0)  # 集約が1つもなければ、残っている raw の全部から
    for resolution in ("1m", "1h"):
        points = await repository.bucket_points(CPP, "temp_air", T0 - 7 * DAY, T0, resolution)
        assert [p.ts for p in points] == [r.ts for r in old]


# ---------------------------------------------------------------- 保持


async def test_retention_boundaries(store: SqliteStore, write_engine: AsyncEngine) -> None:
    """7日・90日・2年・1年：ちょうどの行は残り、1ミリ秒でも過ぎた行は消える。"""
    now = T0
    days = {
        "readings_raw": ("ts", 7),
        "readings_1m": ("bucket_ts", 90),
        "readings_1h": ("bucket_ts", 730),
        "events": ("ts", 365),
        "clock_skew_findings": ("detected_at", 365),
        "requests": ("created_at", 365),
        "holds": ("started_at", 365),
        "schedule_runs": ("planned_at", 365),
        "schedule_run_renewals": ("planned_at", 365),
        "notifications": ("created_at", 365),
        "reports": ("created_at", 730),
    }
    assert expire_targets() == list(days)
    ms = timedelta(milliseconds=1)
    await store.write_batch(
        [
            make_event(now - 365 * DAY, "kept"),
            make_event(now - 365 * DAY - ms, "expired"),
            make_skew(now - 365 * DAY),
            make_skew(now - 365 * DAY - ms),
            *(
                make_reading(now - 7 * DAY - offset, channel=channel)
                for channel in ("temp_air", "soil")
                for offset in (timedelta(0), ms)
            ),
        ]
    )
    async with write_engine.begin() as conn:
        for i, offset in enumerate((timedelta(0), ms)):
            record = make_request(now - 365 * DAY - offset, f"r{i}")
            await _add_request(record, conn)
            hold = make_hold(now - 365 * DAY - offset)
            await _add_hold(hold, conn)
            planned_at = to_ms(now - 365 * DAY - offset)
            run = {"schedule_id": 1, "planned_at": planned_at, "action": {}, "result": "done"}
            run_id = await _add_run(run, conn)
            renewal = {"run_id": run_id, "planned_at": planned_at, "request_id": "r"}
            await _add_renewal({**renewal, "result": "done"}, conn)
            notice = {
                "dedupe_key": "k",
                "channel": "none",
                "kind": "alert",
                "status": "off",
                "attempts": 0,
            }
            notice |= {"title": "t", "body": "b", "created_at": planned_at}
            await conn.execute(Base.metadata.tables["notifications"].insert(), notice)
            report = {"kind": "daily", "period_start": i, "period_end": i + 1, "path": "x"}
            report["created_at"] = to_ms(now - 730 * DAY - offset)
            await conn.execute(Base.metadata.tables["reports"].insert(), report)
        for table in ("readings_1m", "readings_1h"):
            for offset in (timedelta(0), ms):
                await conn.execute(
                    Base.metadata.tables[table].insert(),
                    {
                        "device_id": CPP,
                        "channel": "temp_air",
                        "bucket_ts": to_ms(now - days[table][1] * DAY - offset),
                        "count": 1,
                        "sum": 1.0,
                        "sumsq": 1.0,
                        "min": 1.0,
                        "max": 1.0,
                        "fault_count": 0,
                    },
                )
    for table, (column, kept_days) in days.items():
        series = 2 if table == "readings_raw" else 1
        assert await store.transaction(lambda c, t=table: delete_expired(c, t, now)) == series  # type: ignore[misc]
        async with write_engine.connect() as conn:
            rows = (await conn.execute(text(f"SELECT {column} FROM {table}"))).scalars().all()
        assert rows == [to_ms(now - kept_days * DAY)] * series, table
    with pytest.raises(ValueError, match="devices"):
        await store.transaction(lambda conn: delete_expired(conn, "devices", now))


async def test_expire_returns_free_pages(
    store: SqliteStore, write_engine: AsyncEngine, maintenance: Maintenance
) -> None:
    """期限の切れた行を消したあと、空いたページをすべて返す（incremental_vacuum）。"""
    old = [make_reading(T0 - 8 * DAY + timedelta(seconds=i)) for i in range(20_000)]
    await store.write_batch([*old, make_reading()])

    async def pages() -> tuple[int, int]:
        async with write_engine.connect() as conn:
            count = (await conn.execute(text("PRAGMA page_count"))).scalar_one()
            free = (await conn.execute(text("PRAGMA freelist_count"))).scalar_one()
        return count, free

    before, _ = await pages()
    await maintenance.expire(T0)
    after, free = await pages()
    assert free == 0
    assert after < before / 5


async def test_series_of_lists_every_pair(store: SqliteStore, write_engine: AsyncEngine) -> None:
    pairs = [(CPP, "lux"), (CPP, "soil"), (GW, "cpu_temp"), ("a", "z"), ("z", "a")]
    async with write_engine.connect() as conn:
        assert await series_of(conn, Base.metadata.tables["readings_raw"]) == []
    await store.write_batch(
        [make_reading(at(i), channel=c, device_id=d) for d, c in pairs for i in range(3)]
    )
    async with write_engine.connect() as conn:
        assert await series_of(conn, Base.metadata.tables["readings_raw"]) == sorted(pairs)


# ---------------------------------------------------------------- 予定


def test_schedule_in_asia_tokyo(store: SqliteStore) -> None:
    """毎分5秒・毎時5分・毎日3時（Asia/Tokyo）、stale は5秒ごと、DATA_DROPPED は60秒ごと。"""
    clock = virtual_clock()
    registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
    jobs = Maintenance(
        DbWriter(store, clock), registry, clock, JST, FakeLink()
    ).scheduler.get_jobs()
    now = datetime(2026, 12, 12, 12, 7, 30, tzinfo=JST)
    after = {j.id: j.trigger.get_next_fire_time(None, now) for j in jobs}
    assert after["aggregate_1m"] == now.replace(minute=8, second=5)
    assert after["aggregate_1h"] == now.replace(hour=13, minute=5, second=0)
    assert after["retention"] == datetime(2026, 12, 13, 3, 0, tzinfo=JST)
    stale = next(j for j in jobs if j.id == "stale")
    assert stale.trigger.interval == timedelta(seconds=5)
    dropped = next(j for j in jobs if j.id == "data_dropped")
    assert dropped.trigger.interval == timedelta(seconds=60)
