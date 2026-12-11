"""DeviceRegistry：機器ごとのメモリ上の状態（詳細設計 第2章・第4章）。

- status（online・offline・不明。bridged_by の扱いを含む）、boot_id、mode、bridged_by
- channels の period_ms（state から。まだ無ければプロファイル）
- 最新値（遅延到着では更新しない）、telemetry の device_state
- actuators の level・owner（telemetry から）と min・max・max_on_s（state から）

stale の判定は P2（ここでは period_ms を持つところまで）。保存も P2。
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from iotspec.envelope import Envelope

from envmgr.adapters.profiles import ProfileStore

__all__ = [
    "ActuatorOutput",
    "ActuatorSpec",
    "DeviceRecord",
    "DeviceRegistry",
    "DeviceStatus",
    "LatestReading",
]

DeviceStatus = Literal["online", "offline", "unknown"]


@dataclass(frozen=True)
class LatestReading:
    value: float
    unit: str
    quality: str
    ts: datetime
    received_at: datetime


@dataclass(frozen=True)
class ActuatorOutput:
    level: int
    owner: str | None
    ts: datetime


@dataclass(frozen=True)
class ActuatorSpec:
    min: float
    max: float
    max_on_s: float | None


@dataclass
class DeviceRecord:
    device_id: str
    state_status: str | None = None
    """最新の state の status（online／offline）。state を一度も受けていなければ None。"""
    boot_id: str | None = None
    mode: str | None = None
    bridged_by: str | None = None
    fw_version: str | None = None
    channel_periods: dict[str, int] = field(default_factory=dict)
    actuator_specs: dict[str, ActuatorSpec] = field(default_factory=dict)
    device_state: str | None = None
    latest: dict[str, LatestReading] = field(default_factory=dict)
    actuators: dict[str, ActuatorOutput] = field(default_factory=dict)
    last_state_at: datetime | None = None
    last_seen_at: datetime | None = None


class DeviceRegistry:
    def __init__(self, profiles: ProfileStore) -> None:
        self._profiles = profiles
        self._devices: dict[str, DeviceRecord] = {}

    # ------------------------------------------------------------ 参照

    def get(self, device_id: str) -> DeviceRecord | None:
        return self._devices.get(device_id)

    def device_ids(self) -> list[str]:
        return sorted(self._devices)

    def status(self, device_id: str) -> DeviceStatus:
        """第4章「機器の状態」。

        - offline：最新の state が offline
        - online：最新の state が online で、bridged_by が無いか、bridged_by の機器が online
        - 不明：state を一度も受けていない、または bridged_by の機器が online でない
        """
        return self._status(device_id, frozenset())

    def _status(self, device_id: str, visiting: frozenset[str]) -> DeviceStatus:
        record = self._devices.get(device_id)
        if record is None or record.state_status is None:
            return "unknown"
        if record.state_status == "offline":
            return "offline"
        if record.bridged_by is None:
            return "online"
        if record.bridged_by in visiting:  # 中継の循環（不正な state）は不明とする
            return "unknown"
        upstream = self._status(record.bridged_by, visiting | {device_id})
        return "online" if upstream == "online" else "unknown"

    def period_ms(self, device_id: str, channel: str) -> int | None:
        """チャネルの周期。state の channels[] を優先し、まだ無ければプロファイル。"""
        record = self._devices.get(device_id)
        if record is not None and channel in record.channel_periods:
            return record.channel_periods[channel]
        return self._profiles.period_ms(device_id, channel)

    # ------------------------------------------------------------ 更新

    def _record(self, device_id: str) -> DeviceRecord:
        record = self._devices.get(device_id)
        if record is None:
            record = self._devices[device_id] = DeviceRecord(device_id)
        return record

    def note_seen(self, envelope: Envelope, received_at: datetime) -> None:
        self._record(envelope.device_id).last_seen_at = received_at

    def apply_state(self, envelope: Envelope, received_at: datetime) -> None:
        payload = envelope.payload
        record = self._record(envelope.device_id)
        record.state_status = str(payload["status"])
        record.boot_id = envelope.boot_id
        record.mode = str(payload["mode"])
        record.fw_version = str(payload["fw_version"])
        bridged_by = payload.get("bridged_by")
        record.bridged_by = None if bridged_by is None else str(bridged_by)
        record.channel_periods = {
            str(c["channel"]): int(c["period_ms"]) for c in payload.get("channels", [])
        }
        record.actuator_specs = {
            str(a["id"]): ActuatorSpec(
                float(a["min"]),
                float(a["max"]),
                None if a.get("max_on_s") is None else float(a["max_on_s"]),
            )
            for a in payload.get("actuators", [])
        }
        record.last_state_at = received_at
        record.last_seen_at = received_at

    def apply_telemetry(
        self, envelope: Envelope, received_at: datetime, late_channels: Collection[str] = ()
    ) -> None:
        """最新値と出力を更新する。late_channels（遅延到着）のチャネルは最新値を更新しない。"""
        payload: dict[str, Any] = envelope.payload
        record = self._record(envelope.device_id)
        record.last_seen_at = received_at
        for reading in payload.get("readings", []):
            channel = str(reading["channel"])
            if channel in late_channels:
                continue
            record.latest[channel] = LatestReading(
                value=float(reading["value"]),
                unit=str(reading["unit"]),
                quality=str(reading["quality"]),
                ts=envelope.ts,
                received_at=received_at,
            )
        for actuator in payload.get("actuators", []):
            owner = actuator.get("owner")
            record.actuators[str(actuator["id"])] = ActuatorOutput(
                level=int(actuator["level"]),
                owner=None if owner is None else str(owner),
                ts=envelope.ts,
            )
        if "device_state" in payload:
            record.device_state = str(payload["device_state"])
