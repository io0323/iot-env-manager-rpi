"""計測値と機器の状態のほかの書き込み（OperationStore・ScheduleStore・NotificationStore など）。

すべて DbWriter.submit を通す（第5章）。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from functools import partial
from typing import Any

from sqlalchemy import delete, insert, update
from sqlalchemy.dialects import sqlite
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.models import (
    ApiToken,
    Hold,
    Notification,
    Report,
    Request,
    Schedule,
    ScheduleRun,
    ScheduleRunRenewal,
    User,
)
from envmgr.adapters.db.store import insert_token
from envmgr.adapters.db.time import to_ms
from envmgr.domain.access import Role
from envmgr.domain.holds import EndReason
from envmgr.domain.reports import ReportKind
from envmgr.domain.requests import GATEWAY_TIMEOUT, RequestStatus
from envmgr.domain.schedules import Action, Definition, RunDetail, RunResult
from envmgr.services.records import (
    HoldRecord,
    NotificationRecord,
    ReportRecord,
    RequestRecord,
    ScheduleRecord,
    ScheduleRunRecord,
)
from envmgr.services.writer import DbWriter

__all__ = ["SqliteOperations", "insert_user", "upsert_report"]


def _progress_columns(r: RequestRecord) -> dict[str, Any]:
    return {
        "status": r.status,
        "reason": r.reason,
        "detail": r.detail,
        "cmd_id": r.cmd_id,
        "limited": r.limited,
        "applied": r.applied,
        "attempts": r.attempts,
        "first_sent_at": to_ms(r.first_sent_at),
        "last_sent_at": to_ms(r.last_sent_at),
        "accepted_at": to_ms(r.accepted_at),
        "finished_at": to_ms(r.finished_at),
    }


async def _add_request(r: RequestRecord, conn: AsyncConnection) -> None:
    await conn.execute(
        insert(Request).values(
            request_id=r.request_id,
            origin=r.origin,
            kind=r.kind,
            target=r.target,
            op=r.op,
            args=r.args,
            lease_s=r.lease_s,
            schedule_id=r.schedule_id,
            planned_at=to_ms(r.planned_at),
            hold_id=r.hold_id,
            created_at=to_ms(r.created_at),
            created_by=r.created_by,
            **_progress_columns(r),
        )
    )


async def _save_request(r: RequestRecord, conn: AsyncConnection) -> None:
    await conn.execute(
        update(Request).where(Request.request_id == r.request_id).values(**_progress_columns(r))
    )


async def _note_late(request_id: str, status: RequestStatus, conn: AsyncConnection) -> None:
    await conn.execute(
        update(Request)
        .where(
            Request.request_id == request_id,
            Request.status == "failed",
            Request.detail.is_not(None),  # 作品04が自分で failed にしたもの
        )
        .values(late_status=status)
    )


async def _fail_unfinished(now: datetime, conn: AsyncConnection) -> int:
    result = await conn.execute(
        update(Request)
        .where(Request.status.in_(("pending", "accepted")))
        .values(status="failed", reason=GATEWAY_TIMEOUT, detail="restarted", finished_at=to_ms(now))
    )
    return result.rowcount


async def _add_hold(values: dict[str, Any], conn: AsyncConnection) -> int:
    result = await conn.execute(insert(Hold).values(**values, status="active"))
    key = result.inserted_primary_key
    assert key is not None
    return int(key[0])


async def _end_hold(hold_id: int, reason: EndReason, at: datetime, conn: AsyncConnection) -> None:
    await conn.execute(
        update(Hold)
        .where(Hold.id == hold_id, Hold.status == "active")
        .values(status="ended", end_reason=reason, ended_at=to_ms(at))
    )


async def _end_active(at: datetime, conn: AsyncConnection) -> int:
    result = await conn.execute(
        update(Hold)
        .where(Hold.status == "active")
        .values(status="ended", end_reason="restarted", ended_at=to_ms(at))
    )
    return result.rowcount


def _definition_columns(d: Definition, at: datetime) -> dict[str, Any]:
    return {
        "name": d.name,
        "enabled": d.enabled,
        "mode": d.mode,
        "trigger": d.trigger.to_json(),
        "action": d.action.to_json(),
        "skip_if": [c.to_json() for c in d.skip_if],
        "updated_at": to_ms(at),
    }


async def _add_schedule(values: dict[str, Any], conn: AsyncConnection) -> int:
    key = (await conn.execute(insert(Schedule).values(**values))).inserted_primary_key
    assert key is not None
    return int(key[0])


async def _add_run(values: dict[str, Any], conn: AsyncConnection) -> int | None:
    """一意制約（schedule_id, planned_at）で二重実行を防ぐ。重なれば None。"""
    statement = (
        sqlite.insert(ScheduleRun)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["schedule_id", "planned_at"])
        .returning(ScheduleRun.id)
    )
    return (await conn.execute(statement)).scalar_one_or_none()


async def _add_renewal(values: dict[str, Any], conn: AsyncConnection) -> bool:
    result = await conn.execute(
        sqlite.insert(ScheduleRunRenewal).values(**values).on_conflict_do_nothing()
    )
    return result.rowcount == 1


async def _execute(statement: Any, conn: AsyncConnection) -> None:
    await conn.execute(statement)


async def _fail_unfinished_runs(conn: AsyncConnection) -> None:
    await conn.execute(
        update(ScheduleRun)
        .where(ScheduleRun.result == "sent")
        .values(result="failed", detail="restarted")
    )
    await conn.execute(
        update(ScheduleRunRenewal)
        .where(ScheduleRunRenewal.result == "sent")
        .values(result="failed")
    )


async def _add_notifications(
    records: Sequence[NotificationRecord], conn: AsyncConnection
) -> list[int]:
    ids = []
    for r in records:
        values = {
            "channel": r.channel,
            "dedupe_key": r.dedupe_key,
            "kind": r.kind,
            "title": r.title,
            "body": r.body,
            "created_at": to_ms(r.created_at),
            "sent_at": to_ms(r.sent_at),
            "attempts": r.attempts,
            "status": r.status,
        }
        key = (await conn.execute(insert(Notification).values(**values))).inserted_primary_key
        assert key is not None
        ids.append(int(key[0]))
    return ids


async def upsert_report(
    conn: AsyncConnection,
    *,
    kind: ReportKind,
    period_start: datetime,
    period_end: datetime,
    path: str,
    created_at: datetime,
) -> ReportRecord:
    """レポートの記録。同じ種類・期間の行があれば置き換える（id は変えない）。"""
    changed = {"path": path, "created_at": to_ms(created_at)}
    statement = (
        sqlite.insert(Report)
        .values(
            kind=kind,
            period_start=to_ms(period_start),
            period_end=to_ms(period_end),
            **changed,
        )
        .on_conflict_do_update(index_elements=["kind", "period_start"], set_=changed)
        .returning(Report.id)
    )
    report_id = (await conn.execute(statement)).scalar_one()
    return ReportRecord(report_id, kind, period_start, period_end, path, created_at)


async def insert_user(
    conn: AsyncConnection, name: str, role: Role, password_hash: str, created_at: datetime
) -> None:
    await conn.execute(
        insert(User).values(
            name=name, role=role, password_hash=password_hash, created_at=to_ms(created_at)
        )
    )


class SqliteOperations:
    def __init__(self, writer: DbWriter) -> None:
        self._writer = writer

    async def add_request(self, record: RequestRecord) -> None:
        await self._writer.submit(partial(_add_request, record))

    async def save_request(self, record: RequestRecord) -> None:
        await self._writer.submit(partial(_save_request, record))

    async def note_late_result(self, request_id: str, status: RequestStatus) -> None:
        await self._writer.submit(partial(_note_late, request_id, status))

    async def fail_unfinished_requests(self, now: datetime) -> int:
        return await self._writer.submit(partial(_fail_unfinished, now))

    async def add_hold(
        self,
        *,
        target: str,
        actuator_id: str,
        level: int,
        lease_s: int,
        started_at: datetime,
        until: datetime,
        created_by: str,
    ) -> HoldRecord:
        values = {
            "target": target,
            "actuator_id": actuator_id,
            "level": level,
            "lease_s": lease_s,
            "started_at": to_ms(started_at),
            "until": to_ms(until),
            "created_by": created_by,
        }
        hold_id = await self._writer.submit(partial(_add_hold, values))
        return HoldRecord(
            hold_id, target, actuator_id, level, lease_s, started_at, until, created_by
        )

    async def end_hold(self, hold_id: int, reason: EndReason, at: datetime) -> None:
        await self._writer.submit(partial(_end_hold, hold_id, reason, at))

    async def end_active_holds(self, at: datetime) -> int:
        return await self._writer.submit(partial(_end_active, at))

    # ------------------------------------------------------------ ScheduleStore

    async def add_schedule(self, definition: Definition, at: datetime) -> ScheduleRecord:
        values = _definition_columns(definition, at)
        return ScheduleRecord(
            await self._writer.submit(partial(_add_schedule, values)), definition, at
        )

    async def save_schedule(self, record: ScheduleRecord) -> None:
        values = _definition_columns(record.definition, record.updated_at)
        statement = update(Schedule).where(Schedule.id == record.id).values(**values)
        await self._writer.submit(partial(_execute, statement))

    async def delete_schedule(self, schedule_id: int) -> None:
        statement = delete(Schedule).where(Schedule.id == schedule_id)
        await self._writer.submit(partial(_execute, statement))

    async def add_run(
        self,
        *,
        schedule_id: int,
        planned_at: datetime,
        action: Action,
        result: RunResult,
        request_id: str | None = None,
        detail: RunDetail | None = None,
        ends_at: datetime | None = None,
    ) -> ScheduleRunRecord | None:
        values = {
            "schedule_id": schedule_id,
            "planned_at": to_ms(planned_at),
            "action": action.to_json(),
            "result": result,
            "request_id": request_id,
            "detail": detail,
            "ends_at": to_ms(ends_at),
        }
        run_id = await self._writer.submit(partial(_add_run, values))
        if run_id is None:
            return None
        return ScheduleRunRecord(
            run_id, schedule_id, planned_at, action, result, request_id, detail, ends_at
        )

    async def _update_run(self, run_id: int, **values: Any) -> None:
        statement = update(ScheduleRun).where(ScheduleRun.id == run_id).values(**values)
        await self._writer.submit(partial(_execute, statement))

    async def set_run_result(
        self, run_id: int, result: RunResult, detail: RunDetail | None
    ) -> None:
        await self._update_run(run_id, result=result, detail=detail)

    async def skip_run(self, run_id: int, detail: RunDetail, at: datetime) -> None:
        await self._update_run(
            run_id, result="skipped", detail=detail, request_id=None, ended_at=to_ms(at)
        )

    async def end_run(self, run_id: int, at: datetime) -> None:
        await self._update_run(run_id, ended_at=to_ms(at))

    async def add_renewal(self, run_id: int, planned_at: datetime, request_id: str) -> bool:
        values = {
            "run_id": run_id,
            "planned_at": to_ms(planned_at),
            "request_id": request_id,
            "result": "sent",
        }
        return await self._writer.submit(partial(_add_renewal, values))

    async def set_renewal_result(
        self, run_id: int, planned_at: datetime, result: RunResult
    ) -> None:
        t = ScheduleRunRenewal
        statement = (
            update(t)
            .where(t.run_id == run_id, t.planned_at == to_ms(planned_at))
            .values(result=result)
        )
        await self._writer.submit(partial(_execute, statement))

    async def fail_unfinished_runs(self) -> None:
        await self._writer.submit(_fail_unfinished_runs)

    # ------------------------------------------------------------ 通知・レポート・トークン

    async def add_notifications(self, records: Sequence[NotificationRecord]) -> list[int]:
        return await self._writer.submit(partial(_add_notifications, records))

    async def save_notification(self, record: NotificationRecord) -> None:
        statement = (
            update(Notification)
            .where(Notification.id == record.id)
            .values(status=record.status, attempts=record.attempts, sent_at=to_ms(record.sent_at))
        )
        await self._writer.submit(partial(_execute, statement))

    async def save_report(
        self,
        *,
        kind: ReportKind,
        period_start: datetime,
        period_end: datetime,
        path: str,
        created_at: datetime,
    ) -> ReportRecord:
        return await self._writer.submit(
            lambda conn: upsert_report(
                conn,
                kind=kind,
                period_start=period_start,
                period_end=period_end,
                path=path,
                created_at=created_at,
            )
        )

    async def add_token(self, name: str, role: Role, token_hash: str, at: datetime) -> None:
        await self._writer.submit(lambda conn: insert_token(conn, name, role, token_hash, at))

    async def delete_token(self, token_id: int) -> None:
        statement = delete(ApiToken).where(ApiToken.id == token_id)
        await self._writer.submit(partial(_execute, statement))
