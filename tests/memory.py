"""インメモリの repository（Repository と BatchStore の Protocol を満たす。単体テスト用）。

SQLite の実装と同じ振る舞いをすることは tests/db/test_repository.py で両方に同じテストを掛けて
確かめる。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import cast

from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.domain.access import Role
from envmgr.domain.outages import UPSTREAM_LOST, UPSTREAM_RESTORED, Outage, group_outages
from envmgr.domain.stats import Resolution, Summary
from envmgr.services.ports import DbOp
from envmgr.services.records import (
    ActuatorRecord,
    BucketPoint,
    ClockSkewRecord,
    DbStatus,
    DeviceRecord,
    EventRecord,
    RawPoint,
    ReadingRecord,
    Record,
)


class MemoryRepository:
    def __init__(self) -> None:
        self.readings: dict[tuple[str, str, datetime], ReadingRecord] = {}
        self.latest: dict[tuple[str, str], ReadingRecord] = {}
        self.actuators: dict[tuple[str, str], ActuatorRecord] = {}
        self.device_rows: dict[str, DeviceRecord] = {}
        self.event_rows: dict[str, EventRecord] = {}
        self.skews: list[ClockSkewRecord] = []
        self.buckets: dict[tuple[Resolution, str, str, datetime], Summary] = {}
        self.tokens: dict[str, Role] = {}
        self.batches: list[list[Record]] = []
        """write_batch に成功した呼び出しの中身。"""
        self.failures: list[Exception] = []
        """次の呼び出しから順に送出する例外。"""

    # ------------------------------------------------------------ BatchStore

    def _fail_if_told(self) -> None:
        if self.failures:
            raise self.failures.pop(0)

    async def transaction[T](self, op: DbOp[T]) -> T:
        self._fail_if_told()
        return await op(cast(AsyncConnection, None))

    async def write_batch(self, records: Sequence[Record]) -> int:
        self._fail_if_told()
        self.batches.append(list(records))
        duplicates = 0
        for r in records:
            if isinstance(r, ReadingRecord):
                key = (r.device_id, r.channel, r.ts)
                if key in self.readings:
                    duplicates += 1
                else:
                    self.readings[key] = replace(r, late=False)
                if not r.late:
                    self.latest[r.device_id, r.channel] = replace(r, orig_ts=None)
            elif isinstance(r, ActuatorRecord):
                self.actuators[r.device_id, r.actuator_id] = r
            elif isinstance(r, EventRecord):
                self.event_rows.setdefault(r.msg_id, r)
            elif isinstance(r, DeviceRecord):
                self.device_rows[r.device_id] = r
            else:
                self.skews.append(r)
        for r in records:
            if isinstance(r, ReadingRecord | ActuatorRecord | EventRecord):
                row = self.device_rows.setdefault(r.device_id, DeviceRecord(r.device_id))
                seen = max(r.received_at, row.last_seen_at or r.received_at)
                self.device_rows[r.device_id] = replace(row, last_seen_at=seen)
        return duplicates

    # ------------------------------------------------------------ Repository

    async def status(self) -> DbStatus:
        return DbStatus(ok=True, revision="memory")

    async def devices(self) -> list[DeviceRecord]:
        return [self.device_rows[k] for k in sorted(self.device_rows)]

    async def latest_readings(self) -> list[ReadingRecord]:
        return [self.latest[k] for k in sorted(self.latest)]

    async def latest_actuators(self) -> list[ActuatorRecord]:
        return [self.actuators[k] for k in sorted(self.actuators)]

    def _raw(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> list[ReadingRecord]:
        return [
            r
            for (d, c, ts), r in sorted(self.readings.items())
            if (d, c) == (device_id, channel) and start <= ts < end
        ]

    def _buckets(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[tuple[datetime, Summary]]:
        return [
            (ts, s)
            for (r, d, c, ts), s in sorted(self.buckets.items())
            if (r, d, c) == (resolution, device_id, channel) and start <= ts < end
        ]

    async def raw_points(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> list[RawPoint]:
        return [
            RawPoint(r.ts, r.value, r.quality, r.orig_ts)
            for r in self._raw(device_id, channel, start, end)
        ]

    async def bucket_points(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[BucketPoint]:
        return [
            BucketPoint(ts, s.count, s.sum, s.min, s.max, s.fault_count)
            for ts, s in self._buckets(device_id, channel, start, end, resolution)
        ]

    async def summarize(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> Summary:
        if resolution == "raw":
            rows = self._raw(device_id, channel, start, end)
            parts = [
                Summary(fault_count=1)
                if r.quality == "fault"
                else Summary(1, r.value, r.value**2, r.value, r.value)
                for r in rows
            ]
        else:
            parts = [s for _, s in self._buckets(device_id, channel, start, end, resolution)]
        return Summary(
            count=sum(p.count for p in parts),
            sum=sum(p.sum for p in parts),
            sumsq=sum(p.sumsq for p in parts),
            min=min((p.min for p in parts if p.min is not None), default=None),
            max=max((p.max for p in parts if p.max is not None), default=None),
            fault_count=sum(p.fault_count for p in parts),
        )

    async def events(
        self,
        *,
        device_id: str | None = None,
        severity: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        before: tuple[datetime, str] | None = None,
        limit: int,
    ) -> list[EventRecord]:
        rows = sorted(self.event_rows.values(), key=lambda e: (e.ts, e.msg_id), reverse=True)
        return [
            e
            for e in rows
            if (device_id is None or e.device_id == device_id)
            and (severity is None or e.severity == severity)
            and (start is None or e.ts >= start)
            and (end is None or e.ts < end)
            and (before is None or (e.ts, e.msg_id) < before)
        ][:limit]

    async def last_clock_skews(self) -> list[ClockSkewRecord]:
        last = {s.device_id: s for s in self.skews}
        return [last[k] for k in sorted(last)]

    async def upstream_outages(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[Outage]:
        rows = sorted(self.event_rows.values(), key=lambda e: (e.ts, e.received_at, e.seq))
        return group_outages(
            (e.device_id, e.code, e.ts)
            for e in rows
            if e.code in (UPSTREAM_LOST, UPSTREAM_RESTORED)
            and start <= e.ts < end
            and device_id in (None, e.device_id)
        )

    async def token_role(self, token_hash: str) -> Role | None:
        return self.tokens.get(token_hash)
