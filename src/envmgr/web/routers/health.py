"""GET /health（認証不要。詳細設計 第4章「件数の公開」・第8章）。

時刻は UTC の ISO 8601（ミリ秒、末尾 Z）。件数は起動からの累積。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from iotspec.clock import format_ts

from envmgr.lifecycle import Container
from envmgr.services.records import ClockSkewRecord

__all__ = ["health_payload", "router"]

router = APIRouter()


def _ts(value: datetime | None) -> str | None:
    return None if value is None else format_ts(value)


async def health_payload(container: Container) -> dict[str, Any]:
    link, writer = container.link, container.writer
    db = await container.repository.status()
    skews: list[ClockSkewRecord] = await container.repository.last_clock_skews() if db.ok else []
    return {
        "status": "ok" if db.ok else "degraded",
        "version": container.version,
        "boot_id": container.boot_id,
        "reset_reason": container.boot.reset_reason,
        "platform_reason": container.boot.platform_reason,
        "started_at": _ts(container.started_at),
        "db": {
            "ok": db.ok,
            "revision": db.revision,
            "error": db.error,
            "duplicate_readings": writer.duplicate_readings,
            "failed_batches": writer.failed_batches,
            "failed_records": writer.failed_records,
        },
        "mqtt": {
            "connected": link.connected,
            "last_received_at": _ts(link.last_received_at),
        },
        "counts": {
            **container.ingestor.snapshot_counts(),
            "stale_transitions": container.registry.stale_transitions,
            "queue_dropped": writer.queue_dropped,
        },
        "clock_skew": {s.device_id: _ts(s.detected_at) for s in skews},
    }


@router.get("/health")
async def get_health(request: Request) -> dict[str, Any]:
    container: Container = request.app.state.container
    return await health_payload(container)
