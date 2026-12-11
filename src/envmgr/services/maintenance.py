"""Maintenance：定期処理（詳細設計 第5章「集約と保持」、第4章の stale の判定）。

APScheduler（Asia/Tokyo）は時刻が来たら呼ぶだけで、処理の本体は時刻を引数に取る。
DB への書き込みはすべて DbWriter.submit を通す。
"""

from __future__ import annotations

import logging
from datetime import datetime, tzinfo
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
    delete_expired,
    expire_targets,
    incremental_vacuum,
)
from envmgr.constants import (
    AGGREGATE_1H_AT_MINUTE,
    AGGREGATE_1M_AT_SECOND,
    RETENTION_AT_HOUR,
    STALE_CHECK_INTERVAL_S,
)
from envmgr.domain.stats import hour_window, minute_window
from envmgr.services.registry import DeviceRegistry
from envmgr.services.writer import DbWriter

__all__ = ["Maintenance"]

logger = logging.getLogger(__name__)

_JOB_OPTIONS: Final[dict[str, Any]] = {
    "coalesce": True,  # 遅れてたまった分は1回にまとめる（直前の期間を集計し直すので足りる）
    "max_instances": 1,
    "misfire_grace_time": None,  # 遅れても飛ばさない
}


async def _delete(table: str, now: datetime, conn: AsyncConnection) -> int:
    return await delete_expired(conn, table, now)


class Maintenance:
    def __init__(
        self, writer: DbWriter, registry: DeviceRegistry, clock: Clock, timezone: tzinfo
    ) -> None:
        self._writer = writer
        self._registry = registry
        self._clock = clock
        self.scheduler = AsyncIOScheduler(timezone=timezone, job_defaults=_JOB_OPTIONS)
        for name, trigger, body in (
            ("stale", IntervalTrigger(seconds=STALE_CHECK_INTERVAL_S), self.check_stale),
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

    async def aggregate_minutes(self, now: datetime) -> None:
        """直前の10分を readings_raw から集計し直す。"""
        start, end = minute_window(now)
        await self._writer.submit(lambda conn: aggregate_1m(conn, start, end))

    async def aggregate_hours(self, now: datetime) -> None:
        """直前の2時間を readings_1m から集計し直す。"""
        start, end = hour_window(now)
        await self._writer.submit(lambda conn: aggregate_1h(conn, start, end))

    async def expire(self, now: datetime) -> None:
        """保持期間を過ぎた行を消し、空いたページを返す。テーブルごとに別のトランザクション。"""
        for table in expire_targets():
            deleted = await self._writer.submit(partial(_delete, table, now))
            logger.info("保持期間の削除: %s %d 行", table, deleted)
        await self._writer.submit(incremental_vacuum)
