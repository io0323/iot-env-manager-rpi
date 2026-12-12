"""DbWriter が使う書き込み（詳細設計 第5章「書き込み経路」）。1回の呼び出しが1トランザクション。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import func, insert
from sqlalchemy.dialects.sqlite import insert as upsert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from envmgr.adapters.db.models import (
    ApiToken,
    ClockSkewFinding,
    Device,
    Event,
    LatestActuator,
    LatestReading,
    ReadingRaw,
)
from envmgr.adapters.db.time import to_ms
from envmgr.domain.access import Role
from envmgr.services.ports import DbOp
from envmgr.services.records import (
    ActuatorRecord,
    ClockSkewRecord,
    DeviceRecord,
    EventRecord,
    ReadingRecord,
    Record,
)

__all__ = ["SqliteStore", "insert_token"]


class SqliteStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def transaction[T](self, op: DbOp[T]) -> T:
        async with self._engine.begin() as conn:
            return await op(conn)

    async def write_batch(self, records: Sequence[Record]) -> int:
        async with self._engine.begin() as conn:
            duplicates = await _write_readings(
                conn, [r for r in records if isinstance(r, ReadingRecord)]
            )
            await _write_actuators(conn, [r for r in records if isinstance(r, ActuatorRecord)])
            await _write_events(conn, [r for r in records if isinstance(r, EventRecord)])
            await _write_devices(conn, [r for r in records if isinstance(r, DeviceRecord)])
            await _write_skews(conn, [r for r in records if isinstance(r, ClockSkewRecord)])
            await _touch_devices(conn, records)
        return duplicates


async def _write_readings(conn: AsyncConnection, records: list[ReadingRecord]) -> int:
    if not records:
        return 0
    rows = [
        {
            "device_id": r.device_id,
            "channel": r.channel,
            "ts": to_ms(r.ts),
            "value": r.value,
            "quality": r.quality,
            "unit": r.unit,
            "orig_ts": to_ms(r.orig_ts),
            "received_at": to_ms(r.received_at),
            "boot_id": r.boot_id,
        }
        for r in records
    ]
    # 同じ時刻の値は先着を残す
    result = await conn.execute(upsert(ReadingRaw).on_conflict_do_nothing(), rows)
    # 最新値：遅延到着を除き、あとから受けたもので置き換える（同じ出力は最後の1件だけ書く）
    latest: dict[tuple[str, str], dict[str, Any]] = {
        (r.device_id, r.channel): {k: v for k, v in row.items() if k != "orig_ts"}
        for r, row in zip(records, rows, strict=True)
        if not r.late
    }
    if latest:
        statement = upsert(LatestReading)
        await conn.execute(
            statement.on_conflict_do_update(
                index_elements=["device_id", "channel"],
                set_={
                    name: statement.excluded[name]
                    for name in ("ts", "value", "quality", "unit", "received_at", "boot_id")
                },
            ),
            list(latest.values()),
        )
    return len(rows) - result.rowcount


async def _write_actuators(conn: AsyncConnection, records: list[ActuatorRecord]) -> None:
    latest = {(r.device_id, r.actuator_id): r for r in records}
    if not latest:
        return
    statement = upsert(LatestActuator)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=["device_id", "actuator_id"],
            set_={
                name: statement.excluded[name] for name in ("level", "owner", "ts", "received_at")
            },
        ),
        [
            {
                "device_id": r.device_id,
                "actuator_id": r.actuator_id,
                "level": r.level,
                "owner": r.owner,
                "ts": to_ms(r.ts),
                "received_at": to_ms(r.received_at),
            }
            for r in latest.values()
        ],
    )


async def _write_events(conn: AsyncConnection, records: list[EventRecord]) -> None:
    if not records:
        return
    await conn.execute(
        upsert(Event).on_conflict_do_nothing(),  # 再起動をまたいだ再配送（同じ msg_id）は1件にする
        [
            {
                "msg_id": r.msg_id,
                "device_id": r.device_id,
                "boot_id": r.boot_id,
                "seq": r.seq,
                "code": r.code,
                "severity": r.severity,
                "message": r.message,
                "channel": r.channel,
                "value": r.value,
                "detail": r.detail,
                "ts": to_ms(r.ts),
                "orig_ts": to_ms(r.orig_ts),
                "received_at": to_ms(r.received_at),
            }
            for r in records
        ],
    )


async def _write_devices(conn: AsyncConnection, records: list[DeviceRecord]) -> None:
    latest = {r.device_id: r for r in records}
    if not latest:
        return
    statement = upsert(Device)
    columns = (
        "status",
        "boot_id",
        "mode",
        "bridged_by",
        "fw_version",
        "channels",
        "actuators",
        "last_state_at",
        "last_seen_at",
    )
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=["device_id"],
            set_={name: statement.excluded[name] for name in columns},
        ),
        [
            {
                "device_id": r.device_id,
                "status": r.status,
                "boot_id": r.boot_id,
                "mode": r.mode,
                "bridged_by": r.bridged_by,
                "fw_version": r.fw_version,
                "channels": r.channels,
                "actuators": r.actuators,
                "last_state_at": to_ms(r.last_state_at),
                "last_seen_at": to_ms(r.last_seen_at),
            }
            for r in latest.values()
        ],
    )


async def _write_skews(conn: AsyncConnection, records: list[ClockSkewRecord]) -> None:
    if not records:
        return
    await conn.execute(
        insert(ClockSkewFinding),
        [
            {
                "device_id": r.device_id,
                "kind": r.kind,
                "ts": to_ms(r.ts),
                "received_at": to_ms(r.received_at),
                "skew_ms": r.skew_ms,
                "detected_at": to_ms(r.detected_at),
            }
            for r in records
        ],
    )


async def _touch_devices(conn: AsyncConnection, records: Sequence[Record]) -> None:
    """devices の last_seen_at を進める。state を受けていない機器は status なしで登録する。"""
    seen: dict[str, datetime] = {}
    for r in records:
        if isinstance(r, ReadingRecord | ActuatorRecord | EventRecord):
            seen[r.device_id] = max(r.received_at, seen.get(r.device_id, r.received_at))
    if not seen:
        return
    statement = upsert(Device)
    await conn.execute(
        statement.on_conflict_do_update(
            index_elements=["device_id"],
            set_={
                "last_seen_at": func.max(
                    func.coalesce(Device.last_seen_at, 0), statement.excluded.last_seen_at
                )
            },
        ),
        [
            {"device_id": d, "channels": [], "actuators": [], "last_seen_at": to_ms(at)}
            for d, at in seen.items()
        ],
    )


async def insert_token(
    conn: AsyncConnection, name: str, role: Role, token_hash: str, created_at: datetime
) -> None:
    await conn.execute(
        insert(ApiToken).values(
            name=name, role=role, token_hash=token_hash, created_at=to_ms(created_at)
        )
    )
