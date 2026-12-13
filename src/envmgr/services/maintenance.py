"""Maintenance：定期処理（詳細設計 第5章「集約と保持」、第4章の stale の判定、DATA_DROPPED）。

APScheduler（Asia/Tokyo）は時刻が来たら呼ぶだけで、処理の本体は時刻を引数に取る。
DB への書き込みはすべて DbWriter.submit を通す。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, tzinfo
from functools import partial
from typing import Any, Final

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from iotspec.clock import Clock
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.maintenance import (
    aggregate_1h,
    aggregate_1m,
    bucket_range,
    delete_expired,
    expire_targets,
    incremental_vacuum,
)
from envmgr.constants import (
    AGGREGATE_1H_AT_MINUTE,
    AGGREGATE_1M_AT_SECOND,
    DATA_DROPPED_INTERVAL_S,
    REPORT_AT_HOUR,
    RETENTION_AT_HOUR,
    STALE_CHECK_INTERVAL_S,
)
from envmgr.domain.stats import (
    catch_up_hours_from,
    catch_up_minutes_from,
    hour_window,
    minute_window,
)
from envmgr.services.data_dropped import DataDropReporter, EventLink
from envmgr.services.registry import DeviceRegistry
from envmgr.services.reports import ReportService
from envmgr.services.writer import DbWriter

__all__ = ["Maintenance"]

logger = logging.getLogger(__name__)

_JOB_OPTIONS: Final[dict[str, Any]] = {
    "coalesce": True,  # 遅れてたまった分は1回にまとめる（直前の期間を集計し直すので足りる）
    "max_instances": 1,
    "misfire_grace_time": None,  # 遅れても飛ばさない
}


type _Aggregate = Callable[[AsyncConnection, datetime, datetime], Awaitable[None]]

_CATCH_UP_STEP: Final = timedelta(days=1)
"""集計し直しの1トランザクションの長さ。途中で止まっても、次の起動で続きから始められる。"""


async def _bucket_range(table: str, conn: AsyncConnection) -> tuple[datetime, datetime] | None:
    return await bucket_range(conn, table)


async def _run_aggregate(
    aggregate: _Aggregate, start: datetime, end: datetime, conn: AsyncConnection
) -> None:
    await aggregate(conn, start, end)


async def _delete(table: str, now: datetime, conn: AsyncConnection) -> int:
    return await delete_expired(conn, table, now)


class Maintenance:
    def __init__(
        self,
        writer: DbWriter,
        registry: DeviceRegistry,
        clock: Clock,
        timezone: tzinfo,
        link: EventLink,
        reports: ReportService | None = None,
    ) -> None:
        self._writer = writer
        self._registry = registry
        self._clock = clock
        self._drops = DataDropReporter(writer, link)
        self._reports = reports
        self.scheduler = AsyncIOScheduler(timezone=timezone, job_defaults=_JOB_OPTIONS)
        for name, trigger, body in (
            ("stale", IntervalTrigger(seconds=STALE_CHECK_INTERVAL_S), self.check_stale),
            (
                "data_dropped",
                IntervalTrigger(seconds=DATA_DROPPED_INTERVAL_S),
                self.report_dropped,
            ),
            (
                "aggregate_1m",
                CronTrigger(second=AGGREGATE_1M_AT_SECOND, timezone=timezone),
                self.aggregate_minutes,
            ),
            (
                "aggregate_1h",
                CronTrigger(minute=AGGREGATE_1H_AT_MINUTE, second=0, timezone=timezone),
                self.aggregate_hours,
            ),
            (
                "retention",
                CronTrigger(hour=RETENTION_AT_HOUR, minute=0, second=0, timezone=timezone),
                self.expire,
            ),
            (
                "reports",
                CronTrigger(hour=REPORT_AT_HOUR, minute=0, second=0, timezone=timezone),
                self.create_reports,
            ),
        ):
            self.scheduler.add_job(self._fire, trigger, args=[body], id=name, name=name)

    async def _fire(self, body: Any) -> None:
        await body(self._clock.now())

    def start(self) -> None:
        self.scheduler.start()

    def stop(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)

    # ------------------------------------------------------------ 本体

    async def check_stale(self, now: datetime) -> None:
        self._registry.check_stale(now)

    async def report_dropped(self, now: datetime) -> None:
        """書き込み待ちがあふれて捨てた件数を、まとめて1件の DATA_DROPPED で知らせる。"""
        await self._drops.report()

    async def aggregate_minutes(self, now: datetime) -> None:
        """直前の10分を readings_raw から集計し直す。"""
        start, end = minute_window(now)
        await self._writer.submit(lambda conn: aggregate_1m(conn, start, end))

    async def aggregate_hours(self, now: datetime) -> None:
        """直前の2時間を readings_1m から集計し直す。"""
        start, end = hour_window(now)
        await self._writer.submit(lambda conn: aggregate_1h(conn, start, end))

    async def catch_up(self, now: datetime) -> None:
        """止まっていた間に集約できなかった値を集計し直す（OQ-7）。

        起動時に、定期処理を始める前に一度だけ呼ぶ（定期処理が新しい区間を作ると、最後の区間から
        欠けの始まりが分からなくなる）。集約は何度実行しても同じ結果なので、重なっても害はない。
        いまの分・いまの時は、いつもの定期処理に任せる。
        """
        minutes = await self._writer.submit(partial(_bucket_range, "readings_1m"))
        start = catch_up_minutes_from(None if minutes is None else minutes[1], now)
        await self._aggregate_in_steps(aggregate_1m, start, minute_window(now)[1])

        minutes = await self._writer.submit(partial(_bucket_range, "readings_1m"))
        hours = await self._writer.submit(partial(_bucket_range, "readings_1h"))
        hour_start = catch_up_hours_from(
            None if hours is None else hours[1], None if minutes is None else minutes[0]
        )
        if hour_start is not None:
            await self._aggregate_in_steps(aggregate_1h, hour_start, hour_window(now)[1])
        logger.info("集約を集計し直した: 1分 %s から、1時間 %s から", start, hour_start)

    async def _aggregate_in_steps(
        self, aggregate: _Aggregate, start: datetime, end: datetime
    ) -> None:
        while start < end:
            step_end = min(start + _CATCH_UP_STEP, end)
            await self._writer.submit(partial(_run_aggregate, aggregate, start, step_end))
            start = step_end

    async def create_reports(self, now: datetime) -> None:
        """毎朝：前日の日次と、月曜なら前週の週次。前に失敗したものもここで作り直す。"""
        if self._reports is not None:
            await self._reports.create_missing(now)

    async def expire(self, now: datetime) -> None:
        """保持期間を過ぎた行を消し、空いたページを返す。テーブルごとに別のトランザクション。"""
        if self._reports is not None:
            await self._reports.expire(now)  # ファイルを、場所の書いてある行より先に消す
        for table in expire_targets():
            deleted = await self._writer.submit(partial(_delete, table, now))
            logger.info("保持期間の削除: %s %d 行", table, deleted)
        await self._writer.submit(incremental_vacuum)
