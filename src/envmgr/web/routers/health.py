"""GET /health（認証不要。詳細設計 第4章「件数の公開」・第8章）。

DB は P2 から（今は null）。時刻は UTC の ISO 8601（ミリ秒、末尾 Z）。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from iotspec.clock import format_ts

from envmgr.lifecycle import Container

__all__ = ["health_payload", "router"]

router = APIRouter()


def _ts(value: datetime | None) -> str | None:
    return None if value is None else format_ts(value)


def health_payload(container: Container) -> dict[str, Any]:
    link = container.link
    return {
        "status": "ok",
        "version": container.version,
        "boot_id": container.boot_id,
        "reset_reason": container.boot.reset_reason,
        "platform_reason": container.boot.platform_reason,
        "started_at": _ts(container.started_at),
        "db": None,
        "mqtt": {
            "connected": link.connected,
            "last_received_at": _ts(link.last_received_at),
        },
        "counts": container.ingestor.snapshot_counts(),
    }


@router.get("/health")
async def get_health(request: Request) -> dict[str, Any]:
    container: Container = request.app.state.container
    return health_payload(container)
