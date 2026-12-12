"""EMERGENCY 解除の承認（詳細設計 第6章、D8。共通仕様 第4章 #46）。"""

from __future__ import annotations

from typing import Final

from iotspec.constants import DEVICE_GW_01

from envmgr.services.records import RequestRecord
from envmgr.services.registry import DeviceRegistry
from envmgr.services.requests import Command, RequestTracker

__all__ = ["EMERGENCY", "NotEmergencyError", "approve_normal", "system_mode"]

EMERGENCY: Final = "EMERGENCY"
NORMAL: Final = "NORMAL"


class NotEmergencyError(RuntimeError):
    """gw-01 の mode が EMERGENCY でない。"""


def system_mode(registry: DeviceRegistry) -> str | None:
    """システムのモード（gw-01 の mode）。state を受けていなければ None。"""
    gateway = registry.get(DEVICE_GW_01)
    return None if gateway is None else gateway.mode


async def approve_normal(
    registry: DeviceRegistry, tracker: RequestTracker, created_by: str
) -> RequestRecord:
    """gw-01 に NORMAL への復帰を承認する request を送る。条件が回復したかは作品03が判断する。"""
    if system_mode(registry) != EMERGENCY:
        raise NotEmergencyError(f"システムのモードが {EMERGENCY} ではない")
    return await tracker.submit(
        Command(DEVICE_GW_01, "set_mode", {"mode": NORMAL}),
        origin="approval",
        created_by=created_by,
    )
