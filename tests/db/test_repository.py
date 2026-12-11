"""repository：SQLite の実装とインメモリの実装に同じテストを掛け、振る舞いをそろえる。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Protocol

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore, insert_token
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.domain.access import hash_token
from envmgr.domain.outages import Outage
from envmgr.services.ports import BatchStore, Repository
from tests.helpers import T0
from tests.memory import MemoryRepository
from tests.records import (
    CPP,
    GW,
    at,
    make_actuator,
    make_device,
    make_event,
    make_reading,
    make_skew,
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


async def test_token_is_stored_as_a_hash(
    store: SqliteStore, repository: SqliteRepository, read_engine: AsyncEngine
) -> None:
    hashed = hash_token("app04_plain")
    await store.transaction(lambda conn: insert_token(conn, "ci", "operator", hashed, T0))
    assert await repository.token_role(hashed) == "operator"
    assert await repository.token_role(hash_token("other")) is None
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
