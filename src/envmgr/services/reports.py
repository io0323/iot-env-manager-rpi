"""レポート（詳細設計 第9章「レポート」、FR-10・11、D5）：集めて、HTML にして、保存し、知らせる。

同じ期間なら、いつ何度作っても同じ HTML になるよう、作った時刻は本文に入れない（保持期間を過ぎて
1分集約が消えたあとに作り直したものは、1時間集約で作るので粗くなる）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path

from iotspec.clock import Clock

from envmgr.adapters.db.analytics import AnalyticsReader
from envmgr.constants import (
    PAGE_LIMIT_MAX,
    REPORTS_DIR_NAME,
    RETENTION_EVENTS_DAYS,
    RETENTION_REPORTS_DAYS,
)
from envmgr.domain.outages import UPSTREAM_LOST, UPSTREAM_RESTORED, Outage
from envmgr.domain.reports import Period, due_periods
from envmgr.domain.series import Line, Point, build_line
from envmgr.domain.stats import Summary
from envmgr.domain.thresholds import Thresholds
from envmgr.services.analytics import Analysis, analyze
from envmgr.services.ports import ReportStore, Repository
from envmgr.services.records import EventRecord, ReportRecord
from envmgr.services.registry import DeviceRegistry

__all__ = [
    "ChannelReport",
    "DailyReport",
    "EventCount",
    "NotFinishedError",
    "ReportRenderer",
    "ReportService",
    "WeeklyReport",
]

logger = logging.getLogger(__name__)

_WIDTH = {"1m": timedelta(minutes=1), "1h": timedelta(hours=1)}


@dataclass(frozen=True)
class ChannelReport:
    device_id: str
    channel: str
    unit: str
    found: Analysis
    line: Line
    """日次のグラフ（平均の線と、故障を含む区間）。週次では空。"""
    days: dict[date, Summary]
    """週次の、日ごとの合計（値のない日はない）。日次では空。"""


@dataclass(frozen=True)
class DailyReport:
    period: Period
    channels: list[ChannelReport]
    outages: list[Outage]
    events: list[EventRecord]
    """warning 以上（古い順）。接続断の UPSTREAM_* は outages にまとめる（共通仕様 #54）。"""
    requests: dict[tuple[str, str], int]
    """(origin, status) → 要求の件数。"""
    runs: dict[str, int]
    """result → スケジュールの実行の件数。"""


@dataclass(frozen=True, order=True)
class EventCount:
    device_id: str
    code: str
    severity: str
    count: int


@dataclass(frozen=True)
class WeeklyReport:
    period: Period
    channels: list[ChannelReport]
    events: list[EventCount]
    """接続断は、期間に掛かった断の回数を UPSTREAM_LOST の件数とする（共通仕様 #54）。"""


ReportRenderer = Callable[[DailyReport | WeeklyReport], str]


class NotFinishedError(ValueError):
    """まだ作る時刻になっていない期間。"""


class ReportService:
    def __init__(
        self,
        store: ReportStore,
        repository: Repository,
        reader: AnalyticsReader,
        registry: DeviceRegistry,
        thresholds: Thresholds,
        clock: Clock,
        timezone: tzinfo,
        data_dir: Path,
        render: ReportRenderer,
        on_created: Callable[[ReportRecord], None] | None = None,
    ) -> None:
        self._store = store
        self._repository = repository
        self._reader = reader
        self._registry = registry
        self._thresholds = thresholds
        self._clock = clock
        self._zone = timezone
        self._data_dir = data_dir
        self._render = render
        self._on_created = on_created
        self._lock = asyncio.Lock()
        self._closed = False

    # ------------------------------------------------------------ 作る

    async def create(self, period: Period) -> ReportRecord:
        """作って保存する。同じ期間のものがあれば置き換える。"""
        now = self._clock.now()
        if now < period.due_at:
            raise NotFinishedError(period)
        collect = self._daily if period.kind == "daily" else self._weekly
        data = await collect(period, now)
        html = await asyncio.to_thread(self._render, data)
        path = Path(
            REPORTS_DIR_NAME, f"{period.first.year:04d}", f"{period.kind}-{period.first}.html"
        )
        await asyncio.to_thread(_write, self._data_dir / path, html)
        report = await self._store.save_report(
            kind=period.kind,
            period_start=period.start,
            period_end=period.end,
            path=path.as_posix(),
            created_at=now,
        )
        logger.info("レポートを作った: %s", path)
        return report

    async def create_missing(self, now: datetime) -> None:
        """まだ作っていないもの（直近7日分まで）を作り、知らせる。毎朝6:00と起動時に呼ぶ。

        1つに失敗しても残りは作る。失敗したものは、次に呼ばれたときにまた試す。
        """
        async with self._lock:
            first_data_at = await asyncio.to_thread(self._reader.first_data_at)
            recent = await self._repository.reports(limit=PAGE_LIMIT_MAX)
            made = {(r.kind, r.period_start) for r in recent if self.file_of(r).is_file()}
            for period in due_periods(now, self._zone):
                if self._closed:
                    return
                if (period.kind, period.start) in made:
                    continue
                if first_data_at is None or period.end <= first_data_at:
                    continue  # 使い始める前の期間
                try:
                    report = await self.create(period)
                except Exception:
                    logger.exception("レポートを作れない: %s %s", period.kind, period.first)
                    continue
                if self._on_created is not None:
                    self._on_created(report)

    async def stop(self) -> None:
        """作りかけの1つを終えるまで待ち、残りは次の起動に任せる。"""
        self._closed = True
        async with self._lock:
            pass

    # ------------------------------------------------------------ 読む・消す

    def file_of(self, report: ReportRecord) -> Path:
        return self._data_dir / report.path

    async def html(self, report: ReportRecord) -> str | None:
        """保存した HTML。ファイルがなければ None。"""
        try:
            return await asyncio.to_thread(self.file_of(report).read_text, encoding="utf-8")
        except FileNotFoundError:
            return None

    async def expire(self, now: datetime) -> None:
        """保持期間を過ぎたレポートのファイルを消す。行は保持期間の削除が消す。"""
        limit = now - timedelta(days=RETENTION_REPORTS_DAYS)
        for report in await self._repository.reports_created_before(limit):
            await asyncio.to_thread(self.file_of(report).unlink, missing_ok=True)

    # ------------------------------------------------------------ 集める

    async def _daily(self, period: Period, now: datetime) -> DailyReport:
        start, end = period.start, period.end
        events = [e for e in await self._events(period) if e.severity != "info"]
        requests, runs = await asyncio.to_thread(self._reader.result_counts, start, end)
        return DailyReport(
            period=period,
            channels=await self._channels(period, now),
            outages=await self._outages(period),
            events=events,
            requests=requests,
            runs=runs,
        )

    async def _weekly(self, period: Period, now: datetime) -> WeeklyReport:
        counts: dict[tuple[str, str, str], int] = {}
        for e in await self._events(period):
            key = (e.device_id, e.code, e.severity)
            counts[key] = counts.get(key, 0) + 1
        for outage in await self._outages(period):
            key = (outage.device_id, UPSTREAM_LOST, "warning")
            counts[key] = counts.get(key, 0) + 1
        return WeeklyReport(
            period=period,
            channels=await self._channels(period, now),
            events=sorted(EventCount(*key, count) for key, count in counts.items()),
        )

    async def _channels(self, period: Period, now: datetime) -> list[ChannelReport]:
        """この期間に計測値（故障を含む）のあるチャネル。"""
        channels = []
        for r in await self._repository.latest_readings():
            found = await analyze(
                self._repository,
                self._thresholds,
                r.device_id,
                r.channel,
                period.start,
                period.end,
                now,
            )
            if not found.summary.count and not found.summary.fault_count:
                continue
            line, days = Line(), dict[date, Summary]()
            if period.kind == "daily":
                line = await asyncio.to_thread(self._line, r.device_id, r.channel, found)
            else:
                days = await asyncio.to_thread(
                    self._reader.days, r.device_id, r.channel, period.start, period.end
                )
            channels.append(ChannelReport(r.device_id, r.channel, r.unit, found, line, days))
        return channels

    def _line(self, device_id: str, channel: str, found: Analysis) -> Line:
        """1分集約の平均。切れ目の規則は /charts と同じ。"""
        used = found.exceed_resolution
        points = self._reader.points(device_id, channel, found.start, found.end, used)
        period_ms = self._registry.period_ms(device_id, channel)
        period = max(_WIDTH[used], timedelta(milliseconds=period_ms or 0))
        line = build_line((Point(ts, mean) for ts, mean, _ in points), period)
        line.faults.extend((ts, mean) for ts, mean, faults in points if faults and mean is not None)
        return line

    async def _events(self, period: Period) -> Sequence[EventRecord]:
        """接続断を除くイベント（古い順）。"""
        found: list[EventRecord] = []
        before = None
        while True:
            page = await self._repository.events(
                start=period.start,
                end=period.end,
                before=before,
                exclude_codes=(UPSTREAM_LOST, UPSTREAM_RESTORED),
                limit=PAGE_LIMIT_MAX,
            )
            found += page
            if len(page) < PAGE_LIMIT_MAX:
                return found[::-1]
            before = (page[-1].ts, page[-1].msg_id)

    async def _outages(self, period: Period) -> list[Outage]:
        """期間に掛かった接続断。前から続いていたものも、終わりの時点で続いているものも含む。"""
        since = period.start - timedelta(days=RETENTION_EVENTS_DAYS)
        return [
            o
            for o in await self._repository.upstream_outages(since, period.end)
            if o.restored_at is None or o.restored_at >= period.start
        ]


def _write(path: Path, html: str) -> None:
    """途中で止まっても、壊れたファイルを残さない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(html, encoding="utf-8")
    temporary.replace(path)
