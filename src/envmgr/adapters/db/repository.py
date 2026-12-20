"""参照（詳細設計 第5章・第8章）。読み出し専用の接続を使う。期間はすべて [start, end)。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Table, case, false, func, select, text, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.models import (
    ApiToken,
    Base,
    ClockSkewFinding,
    Device,
    Event,
    Hold,
    LatestActuator,
    LatestReading,
    Notification,
    ReadingRaw,
    Report,
    Request,
    Schedule,
    ScheduleRun,
    ScheduleRunRenewal,
    User,
)
from envmgr.adapters.db.time import from_ms, to_ms
from envmgr.constants import DATA_DROPPED
from envmgr.domain.access import Identity, as_role
from envmgr.domain.holds import HoldStatus
from envmgr.domain.outages import UPSTREAM_LOST, UPSTREAM_RESTORED, Outage, group_outages
from envmgr.domain.schedules import Action, Condition, Definition, Trigger
from envmgr.domain.stats import Resolution, Summary
from envmgr.domain.thresholds import BUCKET_MINUTES, Exceeded, ExceedResolution, Threshold
from envmgr.services.records import (
    ActuatorRecord,
    BucketPoint,
    ClockSkewRecord,
    DbStatus,
    DeviceRecord,
    DroppedTotal,
    EventRecord,
    HoldRecord,
    NotificationRecord,
    RawPoint,
    ReadingRecord,
    ReportRecord,
    RequestRecord,
    ScheduleRecord,
    ScheduleRunRecord,
    TokenRecord,
    UserRecord,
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

    async def exceeded(
        self,
        device_id: str,
        channel: str,
        start: datetime,
        end: datetime,
        resolution: ExceedResolution,
        threshold: Threshold,
    ) -> Exceeded:
        c = _bucket_table(resolution).c
        mean = c["sum"] / c["count"]
        high, low = threshold.high, threshold.low
        (row,) = await self._all(
            select(
                func.count().filter(false() if high is None else mean > high),
                func.count().filter(false() if low is None else mean < low),
            ).where(
                c.device_id == device_id,
                c.channel == channel,
                c.bucket_ts >= to_ms(start),
                c.bucket_ts < to_ms(end),
                c["count"] > 0,
            )
        )
        minutes = BUCKET_MINUTES[resolution]
        return Exceeded(
            None if high is None else row[0] * minutes,
            None if low is None else row[1] * minutes,
        )

    async def events(
        self,
        *,
        device_id: str | None = None,
        severity: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        before: tuple[datetime, str] | None = None,
        exclude_codes: Sequence[str] = (),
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
        if exclude_codes:
            statement = statement.where(t.code.not_in(exclude_codes))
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

    async def dropped_totals(
        self, start: datetime, end: datetime, device_id: str | None = None
    ) -> list[DroppedTotal]:
        t = Event
        source = func.json_extract(t.detail, "$.source")
        count = func.json_extract(t.detail, "$.count")
        statement = (
            select(t.device_id, source, func.sum(count), func.max(t.ts))
            .where(
                t.code == DATA_DROPPED,
                t.ts >= to_ms(start),
                t.ts < to_ms(end),
                # v0.2.8 までに保存した行は、形を検査していない
                func.json_type(t.detail, "$.source") == "text",
                func.json_type(t.detail, "$.count") == "integer",
            )
            .group_by(t.device_id, source)
            .order_by(t.device_id, source)
        )
        if device_id is not None:
            statement = statement.where(t.device_id == device_id)
        return [DroppedTotal(r[0], r[1], r[2], from_ms(r[3])) for r in await self._all(statement)]

    async def request(self, request_id: str) -> RequestRecord | None:
        rows = await self._all(
            select(Request.__table__).where(Request.request_id == request_id).limit(1)
        )
        return _request(rows[0]) if rows else None

    async def requests(
        self, *, before: tuple[datetime, str] | None = None, limit: int
    ) -> list[RequestRecord]:
        t = Request
        statement = (
            select(t.__table__).order_by(t.created_at.desc(), t.request_id.desc()).limit(limit)
        )
        if before is not None:
            statement = statement.where(
                tuple_(t.created_at, t.request_id) < (to_ms(before[0]), before[1])
            )
        return [_request(r) for r in await self._all(statement)]

    async def hold(self, hold_id: int) -> HoldRecord | None:
        rows = await self._all(select(Hold.__table__).where(Hold.id == hold_id))
        return _hold(rows[0]) if rows else None

    async def holds(
        self,
        *,
        status: HoldStatus | None = None,
        before: tuple[datetime, int] | None = None,
        limit: int,
    ) -> list[HoldRecord]:
        t = Hold
        statement = select(t.__table__).order_by(t.started_at.desc(), t.id.desc()).limit(limit)
        if status is not None:
            statement = statement.where(t.status == status)
        if before is not None:
            statement = statement.where(tuple_(t.started_at, t.id) < (to_ms(before[0]), before[1]))
        return [_hold(r) for r in await self._all(statement)]

    async def schedules(self) -> list[ScheduleRecord]:
        statement = select(Schedule.__table__).order_by(Schedule.id)
        return [_schedule(r) for r in await self._all(statement)]

    async def schedule(self, schedule_id: int) -> ScheduleRecord | None:
        rows = await self._all(select(Schedule.__table__).where(Schedule.id == schedule_id))
        return _schedule(rows[0]) if rows else None

    async def schedule_runs(
        self, schedule_id: int, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[ScheduleRunRecord]:
        t, n = ScheduleRun, ScheduleRunRenewal
        statement = (
            select(t.__table__)
            .where(t.schedule_id == schedule_id)
            .order_by(t.planned_at.desc(), t.id.desc())
            .limit(limit)
        )
        if before is not None:
            statement = statement.where(tuple_(t.planned_at, t.id) < (to_ms(before[0]), before[1]))
        rows = await self._all(statement)
        failed = func.sum(case((n.result.in_(("failed", "rejected")), 1), else_=0))
        counts = {
            run_id: (count, failures)
            for run_id, count, failures in await self._all(
                select(n.run_id, func.count(), failed)
                .where(n.run_id.in_([r.id for r in rows]))
                .group_by(n.run_id)
            )
        }
        return [_run(r, *counts.get(r.id, (0, 0))) for r in rows]

    async def open_schedule_runs(self) -> list[ScheduleRunRecord]:
        t = ScheduleRun
        statement = (
            select(t.__table__)
            .where(t.ends_at.is_not(None), t.ended_at.is_(None))
            .order_by(t.planned_at, t.id)
        )
        return [_run(r) for r in await self._all(statement)]

    async def last_covered(self) -> dict[int, datetime]:
        t = ScheduleRun
        # SQLite の2引数の min は、どちらかが NULL なら NULL
        covered = func.coalesce(func.min(t.ended_at, t.ends_at), t.ends_at, t.planned_at)
        rows = await self._all(select(t.schedule_id, func.max(covered)).group_by(t.schedule_id))
        return {schedule_id: from_ms(at) for schedule_id, at in rows}

    async def notifications(
        self, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[NotificationRecord]:
        t = Notification
        statement = select(t.__table__).order_by(t.created_at.desc(), t.id.desc()).limit(limit)
        if before is not None:
            statement = statement.where(tuple_(t.created_at, t.id) < (to_ms(before[0]), before[1]))
        return [_notification(r) for r in await self._all(statement)]

    async def last_notifications(self) -> list[NotificationRecord]:
        t = Notification
        last = (
            select(func.max(t.id))
            .where(t.kind.in_(("alert", "recovery")))
            .group_by(t.dedupe_key, t.channel, t.kind)
        )
        statement = select(t.__table__).where(t.id.in_(last)).order_by(t.id)
        return [_notification(r) for r in await self._all(statement)]

    async def pending_notifications(self) -> list[NotificationRecord]:
        t = Notification
        statement = select(t.__table__).where(t.status == "pending").order_by(t.id)
        return [_notification(r) for r in await self._all(statement)]

    async def reports(
        self, *, before: tuple[datetime, int] | None = None, limit: int
    ) -> list[ReportRecord]:
        t = Report
        statement = select(t.__table__).order_by(t.period_end.desc(), t.id.desc()).limit(limit)
        if before is not None:
            statement = statement.where(tuple_(t.period_end, t.id) < (to_ms(before[0]), before[1]))
        return [_report(r) for r in await self._all(statement)]

    async def report(self, report_id: int) -> ReportRecord | None:
        rows = await self._all(select(Report.__table__).where(Report.id == report_id))
        return _report(rows[0]) if rows else None

    async def reports_created_before(self, limit: datetime) -> list[ReportRecord]:
        t = Report
        statement = select(t.__table__).where(t.created_at < to_ms(limit)).order_by(t.id)
        return [_report(r) for r in await self._all(statement)]

    async def tokens(self) -> list[TokenRecord]:
        t = ApiToken
        rows = await self._all(select(t.id, t.name, t.role, t.created_at).order_by(t.id))
        return [TokenRecord(r.id, r.name, as_role(r.role), from_ms(r.created_at)) for r in rows]

    async def token(self, token_hash: str) -> Identity | None:
        rows = await self._all(
            select(ApiToken.name, ApiToken.role).where(ApiToken.token_hash == token_hash)
        )
        return Identity("token", rows[0][0], as_role(rows[0][1])) if rows else None

    async def user(self, name: str) -> UserRecord | None:
        rows = await self._all(
            select(User.name, User.role, User.password_hash).where(User.name == name)
        )
        return UserRecord(rows[0][0], as_role(rows[0][1]), rows[0][2]) if rows else None


def _notification(r: Any) -> NotificationRecord:
    return NotificationRecord(
        id=r.id,
        channel=r.channel,
        dedupe_key=r.dedupe_key,
        kind=r.kind,
        title=r.title,
        body=r.body,
        created_at=from_ms(r.created_at),
        status=r.status,
        attempts=r.attempts,
        sent_at=from_ms(r.sent_at),
    )


def _report(r: Any) -> ReportRecord:
    return ReportRecord(
        id=r.id,
        kind=r.kind,
        period_start=from_ms(r.period_start),
        period_end=from_ms(r.period_end),
        path=r.path,
        created_at=from_ms(r.created_at),
    )


def _request(r: Any) -> RequestRecord:
    return RequestRecord(
        request_id=r.request_id,
        origin=r.origin,
        kind=r.kind,
        target=r.target,
        op=r.op,
        args=r.args,
        lease_s=r.lease_s,
        created_at=from_ms(r.created_at),
        created_by=r.created_by,
        hold_id=r.hold_id,
        schedule_id=r.schedule_id,
        planned_at=from_ms(r.planned_at),
        status=r.status,
        reason=r.reason,
        detail=r.detail,
        cmd_id=r.cmd_id,
        attempts=r.attempts,
        first_sent_at=from_ms(r.first_sent_at),
        last_sent_at=from_ms(r.last_sent_at),
        accepted_at=from_ms(r.accepted_at),
        finished_at=from_ms(r.finished_at),
        late_status=r.late_status,
        limited=r.limited,
        applied=r.applied,
    )


def _hold(r: Any) -> HoldRecord:
    return HoldRecord(
        id=r.id,
        target=r.target,
        actuator_id=r.actuator_id,
        level=r.level,
        lease_s=r.lease_s,
        started_at=from_ms(r.started_at),
        until=from_ms(r.until),
        created_by=r.created_by,
        status=r.status,
        end_reason=r.end_reason,
        ended_at=from_ms(r.ended_at),
    )


def _schedule(r: Any) -> ScheduleRecord:
    return ScheduleRecord(
        id=r.id,
        definition=Definition(
            name=r.name,
            enabled=r.enabled,
            mode=r.mode,
            trigger=Trigger.from_json(r.trigger),
            action=Action.from_json(r.action),
            skip_if=tuple(Condition(**c) for c in r.skip_if),
        ),
        updated_at=from_ms(r.updated_at),
    )


def _run(r: Any, renewals: int = 0, renewals_failed: int = 0) -> ScheduleRunRecord:
    return ScheduleRunRecord(
        id=r.id,
        schedule_id=r.schedule_id,
        planned_at=from_ms(r.planned_at),
        action=Action.from_json(r.action),
        result=r.result,
        request_id=r.request_id,
        detail=r.detail,
        ends_at=from_ms(r.ends_at),
        ended_at=from_ms(r.ended_at),
        renewals=renewals,
        renewals_failed=renewals_failed,
    )
