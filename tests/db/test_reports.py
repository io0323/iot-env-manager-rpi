"""レポート（詳細設計 第9章「レポート」、FR-10・11）：集計の境界、同じ HTML、作り直し、保持。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from iotspec.clock import VirtualClock
from iotspec.profile import PROFILE_DIR
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.analytics import AnalyticsReader
from envmgr.adapters.db.maintenance import aggregate_1h, aggregate_1m
from envmgr.adapters.db.operations import SqliteOperations, _add_request, _add_run
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.adapters.db.time import to_ms
from envmgr.adapters.profiles import ProfileStore
from envmgr.adapters.reports import render_report
from envmgr.constants import RETENTION_REPORTS_DAYS
from envmgr.domain.reports import Period, period_of
from envmgr.domain.thresholds import Exceeded, Threshold
from envmgr.services.maintenance import Maintenance
from envmgr.services.records import ReadingRecord, ReportRecord
from envmgr.services.registry import DeviceRegistry
from envmgr.services.reports import (
    DailyReport,
    EventCount,
    NotFinishedError,
    ReportService,
    WeeklyReport,
)
from envmgr.services.writer import DbWriter
from tests.helpers import FakeLink, virtual_clock
from tests.records import CPP, GW, make_event, make_reading, make_request

JST = ZoneInfo("Asia/Tokyo")
DAILY = period_of("daily", date(2026, 12, 11), JST)
WEEKLY = period_of("weekly", date(2026, 12, 2), JST)  # 11/30〜12/6
START, END = DAILY.start, DAILY.end
MINUTE = timedelta(minutes=1)
MS = timedelta(milliseconds=1)
DAY = timedelta(days=1)


@dataclass
class Rig:
    service: ReportService
    store: SqliteStore
    repository: SqliteRepository
    clock: VirtualClock
    writer: DbWriter
    data_dir: Path
    collected: list[DailyReport | WeeklyReport]
    created: list[ReportRecord]

    async def fill(self, rows: list[ReadingRecord]) -> None:
        """raw を書き、集約する。"""
        await self.store.write_batch(rows)
        times = [r.ts for r in rows]
        start, end = min(times) - DAY, max(times) + DAY
        await self.store.transaction(lambda c: aggregate_1m(c, start, end))
        await self.store.transaction(lambda c: aggregate_1h(c, start, end))

    async def daily(self, period: Period = DAILY) -> DailyReport:
        await self.service.create(period)
        report = self.collected[-1]
        assert isinstance(report, DailyReport)
        return report

    async def weekly(self) -> WeeklyReport:
        await self.service.create(WEEKLY)
        report = self.collected[-1]
        assert isinstance(report, WeeklyReport)
        return report

    def names(self) -> list[str]:
        return [Path(r.path).stem for r in self.created]


@pytest.fixture
async def rig(
    db_path: Path, tmp_path: Path, store: SqliteStore, repository: SqliteRepository
) -> AsyncIterator[Rig]:
    clock = virtual_clock()
    writer = DbWriter(store, clock)
    writer.start()
    reader = AnalyticsReader(db_path, JST)
    collected: list[DailyReport | WeeklyReport] = []
    created: list[ReportRecord] = []

    def render(report: DailyReport | WeeklyReport) -> str:
        collected.append(report)
        return render_report(report)

    service = ReportService(
        SqliteOperations(writer),
        repository,
        reader,
        DeviceRegistry(ProfileStore(PROFILE_DIR)),
        {(CPP, "temp_air"): Threshold(30.0, None)},
        clock,
        JST,
        tmp_path / "data",
        render,
        on_created=created.append,
    )
    yield Rig(service, store, repository, clock, writer, tmp_path / "data", collected, created)
    await writer.stop()
    reader.close()


def day_rows() -> list[ReadingRecord]:
    """12/11 の値。前後の日の値（999）は入らない。"""
    return [
        make_reading(START - MS, 999.0),
        make_reading(START, 20.0),
        make_reading(START + MINUTE, 32.0),
        make_reading(START + MINUTE + 1000 * MS, 500.0, quality="fault"),
        make_reading(END - MS, 23.0),
        make_reading(END, 999.0),
        make_reading(START - MS, 50.0, channel="soil"),  # この日には値がない
    ]


# ---------------------------------------------------------------- 日次


async def test_daily_statistics_follow_the_japanese_day(rig: Rig) -> None:
    await rig.fill(day_rows())
    report = await rig.daily()
    (c,) = report.channels
    summary = c.found.summary
    assert (c.device_id, c.channel, c.unit) == (CPP, "temp_air", "degC")
    assert (summary.count, summary.min, summary.max, summary.mean) == (3, 20.0, 32.0, 25.0)
    assert summary.fault_count == 1
    assert c.found.exceeded == Exceeded(1, None)
    # 1分集約の点。離れたところで線を切る
    last = END - MINUTE
    assert [p for p in c.line.points if p[1] is not None] == [
        (START, 20.0),
        (START + MINUTE, 32.0),
        (last, 23.0),
    ]
    assert len(c.line.points) == 4
    assert c.line.faults == [(START + MINUTE, 32.0)]


async def test_daily_events(rig: Rig) -> None:
    """warning 以上を古い順に。接続断は、期間に掛かった分を1回にまとめる（#54）。"""
    warning = {"severity": "warning", "code": "SENSOR_FAULT"}
    lost = {"severity": "warning", "code": "UPSTREAM_LOST"}
    await rig.fill(day_rows())
    await rig.store.write_batch(
        [
            make_event(START - MS, "before", **warning),
            make_event(START, "first", **warning),
            make_event(START + MINUTE, "info"),
            make_event(END - MS, "last", severity="critical", code="INTERLOCK_ACTIVE"),
            make_event(END, "after", **warning),
            make_event(START - DAY, "l0", **lost),
            make_event(START - DAY + MINUTE, "r0", code="UPSTREAM_RESTORED"),  # 前日のうちに復旧
            make_event(START - MINUTE, "l1", **lost),
            make_event(START + MINUTE, "l2", **lost),
            make_event(START + 2 * MINUTE, "r2", code="UPSTREAM_RESTORED"),
            make_event(END - MINUTE, "l3", **lost),
            make_event(END + MINUTE, "r3", code="UPSTREAM_RESTORED"),
        ]
    )
    report = await rig.daily()
    assert [e.msg_id for e in report.events] == ["first", "last"]
    assert [(o.lost_at, o.restored_at) for o in report.outages] == [
        (START - MINUTE, START + 2 * MINUTE),
        (END - MINUTE, None),
    ]


async def test_every_event_is_listed(rig: Rig) -> None:
    """一度に読む件数（100）を超えても落とさない。"""
    await rig.fill(day_rows())
    rows = [make_event(START + i * MINUTE, f"e{i}", severity="warning") for i in range(250)]
    await rig.store.write_batch(rows)
    assert [e.msg_id for e in (await rig.daily()).events] == [r.msg_id for r in rows]


async def test_daily_counts(rig: Rig, write_engine: AsyncEngine) -> None:
    await rig.fill(day_rows())
    requests = [
        (START - MS, "manual", "done"),
        (START, "manual", "done"),
        (START, "hold", "done"),
        (START, "hold", "failed"),
        (END - MS, "hold", "done"),
        (END, "manual", "done"),
    ]
    runs = [(START - MS, "done"), (START, "done"), (END - MS, "skipped"), (END, "failed")]
    async with write_engine.begin() as conn:
        for i, (ts, origin, status) in enumerate(requests):
            changes = {"origin": origin, "kind": "manual", "status": status}
            await _add_request(make_request(ts, f"r{i}", **changes), conn)
        for planned_at, result in runs:
            row = {"schedule_id": 1, "planned_at": to_ms(planned_at), "action": {}}
            await _add_run(row | {"result": result}, conn)
    report = await rig.daily()
    assert report.requests == {
        ("manual", "done"): 1,
        ("hold", "done"): 2,
        ("hold", "failed"): 1,
    }
    assert report.runs == {"done": 1, "skipped": 1}


# ---------------------------------------------------------------- 週次


async def test_weekly(rig: Rig) -> None:
    await rig.fill(
        [
            make_reading(WEEKLY.start - DAY, 10.0),  # 前週
            make_reading(WEEKLY.start, 20.0),
            make_reading(WEEKLY.start + DAY - MS, 24.0),  # 月曜の最後
            make_reading(WEEKLY.start + DAY, 30.0),  # 火曜の最初
            make_reading(WEEKLY.end - MS, 26.0),
            make_reading(WEEKLY.end, 999.0),
        ]
    )
    lost = {"severity": "warning", "code": "UPSTREAM_LOST", "device_id": GW}
    await rig.store.write_batch(
        [
            make_event(WEEKLY.start, "b1"),
            make_event(WEEKLY.start + DAY, "b2"),
            make_event(WEEKLY.start, "l1", **lost),
            make_event(WEEKLY.start + MINUTE, "l2", **lost),
        ]
    )
    report = await rig.weekly()
    (c,) = report.channels
    assert {day.day: s.mean for day, s in c.days.items()} == {30: 22.0, 1: 30.0, 6: 26.0}
    assert (c.days[date(2026, 11, 30)].min, c.days[date(2026, 11, 30)].max) == (20.0, 24.0)
    assert c.found.previous.mean == 10.0
    assert c.found.comparison is not None and c.found.comparison.diff == 15.0
    assert report.events == [
        EventCount(GW, "UPSTREAM_LOST", "warning", 1),
        EventCount(CPP, "BOOT", "info", 2),
    ]


# ---------------------------------------------------------------- HTML


async def test_same_input_makes_the_same_html(rig: Rig) -> None:
    """別の時刻に、期間の外の値が増えたあとで作り直しても、1バイトも変わらない。"""
    await rig.fill([*day_rows(), make_reading(WEEKLY.start, 20.0)])
    for period in (DAILY, WEEKLY):
        first = await rig.service.create(period)
        html = rig.service.file_of(first).read_bytes()
        rig.clock.advance(3600)
        await rig.fill([make_reading(END + DAY, 1.0), make_reading(END + DAY, 1.0, channel="soil")])
        second = await rig.service.create(period)
        assert second.id == first.id and second.created_at != first.created_at
        assert rig.service.file_of(second).read_bytes() == html


async def test_saved_file(rig: Rig) -> None:
    await rig.fill(day_rows())
    report = await rig.service.create(DAILY)
    assert report.path == "reports/2026/daily-2026-12-11.html"
    assert [p.name for p in (rig.data_dir / "reports/2026").iterdir()] == ["daily-2026-12-11.html"]
    html = await rig.service.html(report)
    assert html is not None
    assert '<script src="/static/vendor/plotly.min.js"></script>' in html
    assert len(html) < 100_000 and "https://cdn" not in html  # Plotly の本体は入れない
    assert "size: A4 portrait" in html
    assert "figure, tr { break-inside: avoid; }" in html
    assert html.count("<figure>") == 1 and 'id="figure-1"' in html
    assert "日次レポート 2026-12-11（金）" in html
    assert "2026-12-11 00:00:00 〜 2026-12-12 00:00:00（Asia/Tokyo）" in html
    assert "上限 30 を超過：1分" in html


async def test_text_from_devices_is_escaped(rig: Rig) -> None:
    attack = "<script>alert(1)</script>"
    await rig.fill([make_reading(START, channel=attack)])
    await rig.store.write_batch([make_event(START, severity="warning", message=attack)])
    html = await rig.service.html(await rig.service.create(DAILY))
    assert html is not None and attack not in html
    assert "&lt;script&gt;alert(1)" in html


async def test_period_without_readings(rig: Rig) -> None:
    for period in (DAILY, WEEKLY):
        html = await rig.service.html(await rig.service.create(period))
        assert html is not None and "この期間の計測値はありません。" in html


# ---------------------------------------------------------------- 作り直し


ALL = [
    "daily-2026-12-05",
    "daily-2026-12-06",
    "weekly-2026-11-30",
    "daily-2026-12-07",
    "daily-2026-12-08",
    "daily-2026-12-09",
    "daily-2026-12-10",
    "daily-2026-12-11",
]
"""T0（12/12 土 12:00 JST）で、直近7日の間に作るはずだったもの。"""


async def test_missing_reports_are_made_up_to_seven_days_back(rig: Rig) -> None:
    await rig.fill([make_reading(START - 30 * DAY)])
    await rig.service.create_missing(rig.clock.now())
    assert rig.names() == ALL

    rig.created.clear()
    await rig.service.create_missing(rig.clock.now())  # もうある
    assert rig.names() == []
    rig.service.file_of(ReportRecord(1, "daily", START, END, _path(ALL[3]), START)).unlink()
    await rig.service.create_missing(rig.clock.now())  # ファイルがなくなった
    assert rig.names() == [ALL[3]]


def _path(name: str) -> str:
    return f"reports/2026/{name}.html"


async def test_periods_before_the_first_data_are_skipped(rig: Rig) -> None:
    await rig.service.create_missing(rig.clock.now())
    assert rig.names() == []  # まだ1つも受けていない
    await rig.fill([make_reading(START - DAY)])  # 12/10 から使い始めた
    await rig.service.create_missing(rig.clock.now())
    assert rig.names() == ALL[-2:]


async def test_one_failure_does_not_stop_the_others(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    await rig.fill([make_reading(START - 2 * DAY)])
    blocked = rig.data_dir / _path(ALL[-2])
    blocked.mkdir(parents=True)  # 書けない
    await rig.service.create_missing(rig.clock.now())
    assert rig.names() == [ALL[-3], ALL[-1]]
    assert "レポートを作れない: daily 2026-12-10" in caplog.text
    blocked.rmdir()
    await rig.service.create_missing(rig.clock.now() + DAY)  # 次の朝
    assert rig.names() == [ALL[-3], ALL[-1], ALL[-2]]


async def test_unfinished_period_is_refused(rig: Rig) -> None:
    today = period_of("daily", date(2026, 12, 12), JST)
    with pytest.raises(NotFinishedError):
        await rig.service.create(today)
    rig.clock.advance((today.due_at - rig.clock.now()).total_seconds())
    await rig.service.create(today)


async def test_stopped_service_makes_nothing_more(rig: Rig) -> None:
    await rig.fill([make_reading(START - DAY)])
    await rig.service.stop()
    await rig.service.create_missing(rig.clock.now())
    assert rig.names() == []


# ---------------------------------------------------------------- 定期処理


def maintenance(rig: Rig) -> Maintenance:
    registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
    return Maintenance(rig.writer, registry, rig.clock, JST, FakeLink(), rig.service)


async def test_made_every_morning_at_six(rig: Rig) -> None:
    job = maintenance(rig).scheduler.get_job("reports")
    assert job is not None
    now = datetime(2026, 12, 12, 12, 0, tzinfo=JST)
    due = datetime(2026, 12, 13, 6, 0, tzinfo=JST)
    assert job.trigger.get_next_fire_time(None, now) == due
    await rig.fill([make_reading(START)])
    rig.clock.advance((due - rig.clock.now()).total_seconds())
    await job.func(*job.args)
    assert rig.names() == ["daily-2026-12-11", "daily-2026-12-12"]


async def test_expired_files_are_deleted_with_their_rows(rig: Rig) -> None:
    await rig.fill([make_reading(START - 2 * DAY)])
    old = await rig.service.create(DAILY)
    rig.clock.advance(1)
    kept = await rig.service.create(DAILY.previous)
    limit = old.created_at + timedelta(days=RETENTION_REPORTS_DAYS)
    await maintenance(rig).expire(limit + MS)
    assert await rig.repository.reports(limit=10) == [kept]
    assert not rig.service.file_of(old).exists() and rig.service.file_of(kept).exists()
    assert await rig.service.html(old) is None
