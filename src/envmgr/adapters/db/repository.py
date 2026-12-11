"""参照（詳細設計 第5章・第8章）。読み出し専用の接続を使う。期間はすべて [start, end)。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Table, func, select, text, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.models import (
    ApiToken,
    Base,
    ClockSkewFinding,
    Device,
    Event,
    LatestActuator,
    LatestReading,
    ReadingRaw,
)
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.domain.access import Role, as_role
from envmgr.domain.outages import UPSTREAM_LOST, UPSTREAM_RESTORED, Outage, group_outages
from envmgr.domain.stats import Resolution, Summary
from envmgr.services.records import (
    ActuatorRecord,
    BucketPoint,
    ClockSkewRecord,
    DbStatus,
    DeviceRecord,
    EventRecord,
    RawPoint,
    ReadingRecord,
)

__all__ = ["SqliteRepository"]


def _bucket_table(resolution: Resolution) -> Table:
    return Base.metadata.tables[f"readings_{resolution}"]


class SqliteRepository:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def _all(self, statement: Any) -> list[Any]:
        async with self._engine.connect() as conn:
            return list((await conn.execute(statement)).all())

    async def status(self) -> DbStatus:
        try:
            rows = await self._all(text("SELECT version_num FROM alembic_version"))
        except (SQLAlchemyError, OSError) as exc:
            return DbStatus(ok=False, error=type(exc).__name__)
        return DbStatus(ok=bool(rows), revision=rows[0][0] if rows else None)

    async def devices(self) -> list[DeviceRecord]:
        rows = await self._all(select(Device.__table__).order_by(Device.device_id))
        return [
            DeviceRecord(
                device_id=r.device_id,
                status=r.status,
                boot_id=r.boot_id,
                mode=r.mode,
                bridged_by=r.bridged_by,
                fw_version=r.fw_version,
                channels=r.channels,
                actuators=r.actuators,
                last_state_at=from_ms(r.last_state_at),
                last_seen_at=from_ms(r.last_seen_at),
            )
            for r in rows
        ]

    async def latest_readings(self) -> list[ReadingRecord]:
        rows = await self._all(
            select(LatestReading.__table__).order_by(LatestReading.device_id, LatestReading.channel)
        )
        return [
            ReadingRecord(
                device_id=r.device_id,
                channel=r.channel,
                ts=from_ms(r.ts),
                value=r.value,
                quality=r.quality,
                unit=r.unit,
                received_at=from_ms(r.received_at),
                boot_id=r.boot_id,
            )
            for r in rows
        ]

    async def latest_actuators(self) -> list[ActuatorRecord]:
        rows = await self._all(
            select(LatestActuator.__table__).order_by(
                LatestActuator.device_id, LatestActuator.actuator_id
            )
        )
        return [
            ActuatorRecord(
                device_id=r.device_id,
                actuator_id=r.actuator_id,
                level=r.level,
                owner=r.owner,
                ts=from_ms(r.ts),
                received_at=from_ms(r.received_at),
            )
            for r in rows
        ]

    async def raw_points(
        self, device_id: str, channel: str, start: datetime, end: datetime
    ) -> list[RawPoint]:
        t = ReadingRaw
        rows = await self._all(
            select(t.ts, t.value, t.quality, t.orig_ts)
            .where(
                t.device_id == device_id,
                t.channel == channel,
                t.ts >= to_ms(start),
                t.ts < to_ms(end),
            )
            .order_by(t.ts)
        )
        return [RawPoint(from_ms(r.ts), r.value, r.quality, from_ms(r.orig_ts)) for r in rows]

    async def bucket_points(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> list[BucketPoint]:
        c = _bucket_table(resolution).c
        rows = await self._all(
            select(c.bucket_ts, c["count"], c["sum"], c["min"], c["max"], c.fault_count)
            .where(
                c.device_id == device_id,
                c.channel == channel,
                c.bucket_ts >= to_ms(start),
                c.bucket_ts < to_ms(end),
            )
            .order_by(c.bucket_ts)
        )
        return [BucketPoint(from_ms(r[0]), r[1], r[2], r[3], r[4], r[5]) for r in rows]

    async def summarize(
        self, device_id: str, channel: str, start: datetime, end: datetime, resolution: Resolution
    ) -> Summary:
        if resolution == "raw":
            c: Any = Base.metadata.tables["readings_raw"].c
            good = c.quality != "fault"
            columns: list[Any] = [
                func.count().filter(good),
                func.sum(c.value).filter(good),
                func.sum(c.value * c.value).filter(good),
                func.min(c.value).filter(good),
                func.max(c.value).filter(good),
                func.count().filter(~good),
            ]
            ts = c.ts
        else:
            c = _bucket_table(resolution).c
            columns = [
                func.sum(c["count"]),
                func.sum(c["sum"]),
                func.sum(c.sumsq),
                func.min(c["min"]),
                func.max(c["max"]),
                func.sum(c.fault_count),
            ]
            ts = c.bucket_ts
        (row,) = await self._all(
            select(*columns).where(
                c.device_id == device_id,
                c.channel == channel,
                ts >= to_ms(start),
                ts < to_ms(end),
            )
        )
        return Summary(row[0] or 0, row[1] or 0.0, row[2] or 0.0, row[3], row[4], row[5] or 0)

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
        t = Event
        statement = select(t.__table__).order_by(t.ts.desc(), t.msg_id.desc()).limit(limit)
        if device_id is not None:
            statement = statement.where(t.device_id == device_id)
        if severity is not None:
            statement = statement.where(t.severity == severity)
        if start is not None:
            statement = statement.where(t.ts >= to_ms(start))
        if end is not None:
            statement = statement.where(t.ts < to_ms(end))
        if before is not None:
            statement = statement.where(tuple_(t.ts, t.msg_id) < (to_ms(before[0]), before[1]))
        return [
            EventRecord(
                msg_id=r.msg_id,
                device_id=r.device_id,
                boot_id=r.boot_id,
                seq=r.seq,
                code=r.code,
                severity=r.severity,
                ts=from_ms(r.ts),
                received_at=from_ms(r.received_at),
                detail=r.detail,
                message=r.message,
                channel=r.channel,
                value=r.value,
                orig_ts=from_ms(r.orig_ts),
            )
            for r in await self._all(statement)
        ]

    async def last_clock_skews(self) -> list[ClockSkewRecord]:
        t = ClockSkewFinding
        last = select(func.max(t.id)).group_by(t.device_id)
        rows = await self._all(select(t.__table__).where(t.id.in_(last)).order_by(t.device_id))
        return [
            ClockSkewRecord(
                device_id=r.device_id,
                kind=r.kind,
                ts=from_ms(r.ts),
                received_at=from_ms(r.received_at),
                skew_ms=r.skew_ms,
                detected_at=from_ms(r.detected_at),
            )
            for r in rows
        ]

    async def upstream_outages(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[Outage]:
        t = Event
        statement = (
            select(t.device_id, t.code, t.ts)
            .where(
                t.code.in_((UPSTREAM_LOST, UPSTREAM_RESTORED)),
                t.ts >= to_ms(start),
                t.ts < to_ms(end),
            )
            .order_by(t.ts, t.received_at, t.seq)
        )
        if device_id is not None:
            statement = statement.where(t.device_id == device_id)
        return group_outages((r[0], r[1], from_ms(r[2])) for r in await self._all(statement))

    async def token_role(self, token_hash: str) -> Role | None:
        rows = await self._all(select(ApiToken.role).where(ApiToken.token_hash == token_hash))
        return as_role(rows[0][0]) if rows else None
