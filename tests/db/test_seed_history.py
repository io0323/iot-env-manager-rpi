"""app04 seed-history（詳細設計 第10章「模擬データ」）：同じ種で同じデータ、保持の形。"""

from __future__ import annotations

import hashlib
import shutil
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from itertools import pairwise
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from iotspec.profile import load_profile
from iotspec.sim.scenario import load_scenario
from sqlalchemy import text

from envmgr.adapters.db.engine import reader_engine, writer_engine
from envmgr.adapters.db.maintenance import delete_expired, expire_targets
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.adapters.db.time import to_ms
from envmgr.sim.history import SERIES, Series, seed_history
from tests.helpers import T0
from tests.records import CPP, make_reading

JST = ZoneInfo("Asia/Tokyo")
DAY = timedelta(days=1)
NOW = T0 + timedelta(minutes=34, seconds=56)
TABLES = ("readings_raw", "readings_1m", "readings_1h")

FEW = tuple(s for s in SERIES if s.channel in {"temp_air", "soil", "cpu_temp"})
"""時間の掛かるテストで使う系列（乱数列は系列ごとに独立なので、少なくしても値は変わらない）。"""

Seed = Callable[..., Awaitable[tuple[dict[str, int], Path]]]


@pytest.fixture
def seed(migrated_template: Path, tmp_path: Path) -> Seed:
    async def run(
        name: str, *, days: int, seed: int, now: datetime = NOW, series: Sequence[Series] = FEW
    ) -> tuple[dict[str, int], Path]:
        path = tmp_path / f"{name}.db"
        if not path.exists():
            shutil.copy(migrated_template, path)
        engine = writer_engine(path)
        try:
            store = SqliteStore(engine)
            rows = await seed_history(
                store, now=now, days=days, seed=seed, timezone=JST, series_list=series
            )
        finally:
            await engine.dispose()
        return rows, path

    return run


async def digest(path: Path) -> dict[str, str]:
    engine = reader_engine(path)
    result = {}
    try:
        async with engine.connect() as conn:
            for table in TABLES:
                rows = (await conn.execute(text(f"SELECT * FROM {table}"))).all()
                result[table] = hashlib.sha256(repr(rows).encode()).hexdigest()
    finally:
        await engine.dispose()
    return result


async def test_same_seed_makes_the_same_data(seed: Seed) -> None:
    first, a = await seed("a", days=1, seed=7)
    second, b = await seed("b", days=1, seed=7)
    other, c = await seed("c", days=1, seed=8)
    assert first == second == other
    assert await digest(a) == await digest(b)
    for table in TABLES:
        assert (await digest(a))[table] != (await digest(c))[table]
    # 同じ DB にもう一度作っても変わらない
    before = await digest(a)
    assert (await seed("a", days=1, seed=7))[0] == first
    assert await digest(a) == before


async def test_value_at_a_time_does_not_depend_on_when_it_is_made(seed: Seed) -> None:
    _, a = await seed("a", days=1, seed=1)
    _, b = await seed("b", days=1, seed=1, now=NOW + timedelta(hours=5))
    start, end = NOW - timedelta(hours=6), NOW - timedelta(hours=1)
    points = []
    for path in (a, b):
        engine = reader_engine(path)
        points.append(await SqliteRepository(engine).raw_points(CPP, "temp_air", start, end))
        await engine.dispose()
    assert points[0] == points[1]
    assert len(points[0]) == 5 * 1800


async def test_tables_follow_the_retention(seed: Seed) -> None:
    """raw は直近7日、1m は90日、1h はそれより前も。保持期間の削除で消える行を作らない。"""
    _, path = await seed("a", days=100, seed=0)
    engine = writer_engine(path)
    store, now = SqliteStore(engine), to_ms(NOW)
    hour, day = 3_600_000, 86_400_000
    try:
        async with engine.connect() as conn:
            for table, column, days in (
                ("readings_raw", "ts", 7),
                ("readings_1m", "bucket_ts", 90),
                ("readings_1h", "bucket_ts", 100),
            ):
                query = f"SELECT MIN({column}), MAX({column}) FROM {table}"
                oldest, newest = (await conn.execute(text(query))).one()
                assert 0 <= oldest - (now - days * day) < hour, table
                assert 0 < now - newest < 2 * hour, table
            # 隙間も重なりもない：1h は時の区切りごとに全系列が1行ずつ
            query = "SELECT COUNT(*), COUNT(DISTINCT bucket_ts) FROM readings_1h"
            total, distinct = (await conn.execute(text(query))).one()
            # 12-12 03:34 までの100日のうち、欠けのない時間（始まりと終わりの端数の分で1つ少ない）
            assert distinct == 100 * 24 - 1
            assert total == distinct * len(FEW)
            query = (
                "SELECT COUNT(*) FROM readings_1m WHERE min > sum / count OR max < sum / count "
                "OR sumsq / count - (sum / count) * (sum / count) < -0.001"
            )
            assert (await conn.execute(text(query))).scalar_one() == 0
        for table in expire_targets():
            deleted = await store.transaction(
                lambda conn, t=table: delete_expired(conn, t, NOW)  # type: ignore[misc]
            )
            assert deleted == 0, table
    finally:
        await engine.dispose()


async def test_shape_of_the_signals(seed: Seed) -> None:
    _, path = await seed("a", days=5, seed=0, series=SERIES)
    engine = reader_engine(path)
    repository = SqliteRepository(engine)

    async def mean(channel: str, at: datetime) -> float:
        hour = timedelta(hours=1)
        summary = await repository.summarize(CPP, channel, at, at + hour, "raw")
        assert summary.mean is not None
        return summary.mean

    try:
        day = datetime(2026, 12, 10, tzinfo=JST)
        noon, night = day + timedelta(hours=14), day + timedelta(hours=2)
        assert await mean("temp_air", noon) > await mean("temp_air", night) + 8
        assert await mean("lux", night) == 0.0
        assert await mean("lux", day + timedelta(hours=12)) > 15_000
        soil = [await mean("soil", day + i * timedelta(hours=6)) for i in range(-8, 8)]
        steps = [b - a for a, b in pairwise(soil)]
        assert max(steps) > 15  # 給水後の上昇
        assert sum(s < 0 for s in steps) >= 13  # それ以外は減少
    finally:
        await engine.dispose()


async def test_real_readings_are_not_overwritten(seed: Seed) -> None:
    _, path = await seed("a", days=1, seed=0)
    engine = writer_engine(path)
    ts = NOW.replace(second=0) - timedelta(hours=2)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM readings_raw"))
    await SqliteStore(engine).write_batch([make_reading(ts, -40.0)])
    await engine.dispose()
    await seed("a", days=1, seed=0)
    engine = reader_engine(path)
    repository = SqliteRepository(engine)
    (point,) = await repository.raw_points(CPP, "temp_air", ts, ts + timedelta(seconds=1))
    (bucket,) = await repository.bucket_points(CPP, "temp_air", ts, ts + timedelta(minutes=1), "1m")
    latest = await repository.latest_readings()
    await engine.dispose()
    assert point.value == -40.0
    assert bucket.min == -40.0
    assert [r.value for r in latest] == [-40.0]  # 最新値には触らない


def test_series_cover_the_profiles() -> None:
    """mcu-cpp-01 の7チャネルと gw-01 の自己監視4チャネル。"""
    by_device: dict[str, set[str]] = {}
    for series in SERIES:
        by_device.setdefault(series.device_id, set()).add(series.channel)
    assert by_device[CPP] == {c.channel for c in load_profile(CPP).channels}
    assert len(by_device[CPP]) == 7
    assert by_device["gw-01"] == {"cpu_temp", "cpu_usage", "mem_used", "disk_used"}


def test_own_scenario_is_valid() -> None:
    """自前のシナリオは共通仕様の検証を通り、mcu_cpp_01 に7チャネル分の信号を持つ（#53）。"""
    path = Path(__file__).parents[2] / "sim" / "scenarios" / "app04_demo.yaml"
    scenario = load_scenario(path)
    devices = {d.device_id: d for d in scenario.devices}
    assert set(devices) == {CPP, "gw-01"}
    assert len(devices[CPP].signals) == 7
