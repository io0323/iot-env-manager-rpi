"""分析（詳細設計 第9章、FR-05）：しきい値超過時間、直前の期間との比較、CSV。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from envmgr.adapters.db import analytics
from envmgr.adapters.db.analytics import AnalyticsReader
from envmgr.adapters.db.maintenance import aggregate_1h, aggregate_1m
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.domain.stats import Comparison, Summary, compare
from envmgr.domain.thresholds import Exceeded, Threshold
from envmgr.services.analytics import analyze
from envmgr.services.records import ReadingRecord
from tests.helpers import T0
from tests.memory import MemoryRepository
from tests.records import CPP, at, make_reading

JST = ZoneInfo("Asia/Tokyo")
LIMITS = Threshold(30.0, 10.0)


@pytest.fixture
def reader(db_path: Path) -> Iterator[AnalyticsReader]:
    reader = AnalyticsReader(db_path, JST)
    yield reader
    reader.close()


async def fill(store: SqliteStore, rows: list[ReadingRecord]) -> None:
    """raw を書き、前後1日を集約する。"""
    await store.write_batch(rows)
    start, end = T0 - timedelta(days=1), T0 + timedelta(days=1)
    await store.transaction(lambda conn: aggregate_1m(conn, start, end))
    await store.transaction(lambda conn: aggregate_1h(conn, start, end))


MINUTES = [
    [31.0, 33.0],  # 超えている
    [29.0, 33.0],  # 平均31：超えている（29の値があっても）
    [29.0, 31.0],  # 平均30ちょうど：超えていない
    [9.0],  # 下回っている
    [10.0],  # ちょうど：下回っていない
]


def minute_rows() -> list[ReadingRecord]:
    rows = [
        make_reading(at(60 * m + s), value)
        for m, values in enumerate(MINUTES)
        for s, value in enumerate(values)
    ]
    # 故障の値は、その分の平均に入れない。故障だけの分は数えない
    rows.append(make_reading(at(60 * 2 + 30), 500.0, quality="fault"))
    rows.append(make_reading(at(60 * 5), 500.0, quality="fault"))
    return rows


async def test_exceeded_minutes(store: SqliteStore, repository: SqliteRepository) -> None:
    """1分平均がしきい値を超えた分数。ちょうどは数えず、fault は除く。"""
    await fill(store, minute_rows())
    memory = MemoryRepository()
    for m in range(6):
        memory.buckets["1m", CPP, "temp_air", at(60 * m)] = await repository.summarize(
            CPP, "temp_air", at(60 * m), at(60 * m + 60), "raw"
        )
    for repo in (repository, memory):
        assert await repo.exceeded(CPP, "temp_air", T0, at(3600), "1m", LIMITS) == Exceeded(2, 1)
        high = await repo.exceeded(CPP, "temp_air", at(60), at(120), "1m", Threshold(high=30.0))
        assert high == Exceeded(1, None)
        low = await repo.exceeded(CPP, "temp_air", at(86400), at(90000), "1m", Threshold(low=1.0))
        assert low == Exceeded(None, 0)


async def test_long_periods_count_by_hour(store: SqliteStore, repository: SqliteRepository) -> None:
    """90日を超える期間は1時間平均で数える。1分だけの超過は均される。"""
    hot = [make_reading(at(3600 + 60 * m), 40.0) for m in range(60)]
    spike = [make_reading(at(7200 + 60 * m), 99.0 if m == 0 else 20.0) for m in range(60)]
    await fill(store, hot + spike)
    end = at(4 * 3600)

    async def count(days: float) -> tuple[str, Exceeded | None]:
        start = end - timedelta(days=days)
        found = await analyze(
            repository, {(CPP, "temp_air"): LIMITS}, CPP, "temp_air", start, end, end
        )
        return found.exceed_resolution, found.exceeded

    assert await count(90) == ("1m", Exceeded(61, 0))
    assert await count(91) == ("1h", Exceeded(60, 0))


async def test_comparison_with_the_previous_period(
    store: SqliteStore, repository: SqliteRepository
) -> None:
    """同じ長さの直前の期間 [from − 長さ, from) と、平均の差・変化率を比べる。"""
    await fill(
        store,
        [
            make_reading(at(-3601), 1000.0),  # 直前の期間より前
            make_reading(at(-3600), 18.0),
            make_reading(at(-1), 22.0),
            make_reading(at(-2), 999.0, quality="fault"),
            make_reading(T0, 25.0),
            make_reading(at(3600), 1000.0),  # 終わりは含まない
        ],
    )
    found = await analyze(repository, {}, CPP, "temp_air", T0, at(3600), at(3600))
    assert (found.previous_start, found.previous.mean, found.summary.mean) == (at(-3600), 20, 25)
    assert found.comparison == Comparison(5.0, 0.25)
    assert found.threshold is None and found.exceeded is None
    empty = await analyze(repository, {}, CPP, "soil", T0, at(3600), at(3600))
    assert empty.comparison is None


def test_change_rate() -> None:
    assert compare(Summary(1, -4.0), Summary(1, -5.0)) == Comparison(1.0, 0.2)
    assert compare(Summary(1, 3.0), Summary(1, 0.0)) == Comparison(3.0, None)
    assert compare(Summary(), Summary(1, 1.0)) is None
    assert compare(Summary(1, 1.0), Summary()) is None


async def test_csv_is_read_in_chunks(
    store: SqliteStore, reader: AnalyticsReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(analytics, "EXPORT_CHUNK_ROWS", 2)
    await fill(store, [make_reading(at(s), float(s), channel="soil") for s in range(5)])
    chunks = list(reader.csv(CPP, "soil", at(1), at(5), "raw"))
    assert chunks[0] == "﻿ts,device_id,channel,value,quality\r\n"
    assert [c.count("\r\n") for c in chunks[1:]] == [2, 2]
    rows = "".join(chunks[1:]).split("\r\n")
    assert rows[0] == "2026-12-12 12:00:01.000,mcu-cpp-01,soil,1.0,good"
    assert [r.split(",")[3] for r in rows[:-1]] == ["1.0", "2.0", "3.0", "4.0"]
    assert list(reader.csv(CPP, "none", T0, at(5), "1h")) == [
        "﻿ts,device_id,channel,mean,min,max,count,fault_count\r\n"
    ]


async def test_csv_of_aggregates(store: SqliteStore, reader: AnalyticsReader) -> None:
    await fill(
        store,
        [
            make_reading(T0, 20.0),
            make_reading(at(1), 25.0),
            make_reading(at(60), 99.0, quality="fault"),
        ],
    )
    _, body = reader.csv(CPP, "temp_air", T0, at(120), "1m")
    assert body.split("\r\n") == [
        "2026-12-12 12:00:00,mcu-cpp-01,temp_air,22.5,20.0,25.0,2,0",
        "2026-12-12 12:01:00,mcu-cpp-01,temp_air,,,,0,1",
        "",
    ]
