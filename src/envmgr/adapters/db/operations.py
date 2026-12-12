"""要求・保持の書き込み（OperationStore の実装）。すべて DbWriter.submit を通す（第5章）。"""

from __future__ import annotations

from datetime import datetime
from functools import partial
from typing import Any

from sqlalchemy import insert, update
from sqlalchemy.ext.asyncio import AsyncConnection

from envmgr.adapters.db.models import Hold, Request, User
from envmgr.adapters.db.time import to_ms
from envmgr.domain.access import Role
from envmgr.domain.holds import EndReason
from envmgr.domain.requests import GATEWAY_TIMEOUT, RequestStatus
from envmgr.services.records import HoldRecord, RequestRecord
from envmgr.services.writer import DbWriter

__all__ = ["SqliteOperations", "insert_user"]


def _progress_columns(r: RequestRecord) -> dict[str, Any]:
    return {
        "status": r.status,
        "reason": r.reason,
        "detail": r.detail,
        "cmd_id": r.cmd_id,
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
