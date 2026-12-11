"""取り込みから保存へ渡す記録と、保存から読む行。時刻は UTC の aware datetime。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

__all__ = [
    "ActuatorRecord",
    "BucketPoint",
    "ClockSkewRecord",
    "DbStatus",
    "DeviceRecord",
    "EventRecord",
    "RawPoint",
    "ReadingRecord",
    "Record",
]


@dataclass(frozen=True)
class ReadingRecord:
    """計測値1件（readings_raw・latest_readings）。"""

    device_id: str
    channel: str
    ts: datetime
    value: float
    quality: str
    unit: str
    received_at: datetime
    boot_id: str
    orig_ts: datetime | None = None
    late: bool = False
    """遅延到着。時系列には残すが、最新値は上書きしない。"""


@dataclass(frozen=True)
class ActuatorRecord:
    """telemetry の出力1件（latest_actuators）。"""

    device_id: str
    actuator_id: str
    level: int
    owner: str | None
    ts: datetime
    received_at: datetime


@dataclass(frozen=True)
class EventRecord:
    msg_id: str
    device_id: str
    boot_id: str
    seq: int
    code: str
    severity: str
    ts: datetime
    received_at: datetime
    detail: dict[str, Any] | None = None
    message: str | None = None
    channel: str | None = None
    value: float | None = None
    orig_ts: datetime | None = None


@dataclass(frozen=True)
class DeviceRecord:
    """最新の state（devices）。status が None なら state を一度も受けていない。"""

    device_id: str
    status: str | None = None
    boot_id: str | None = None
    mode: str | None = None
    bridged_by: str | None = None
    fw_version: str | None = None
    channels: list[dict[str, Any]] = field(default_factory=list)
    actuators: list[dict[str, Any]] = field(default_factory=list)
    last_state_at: datetime | None = None
    last_seen_at: datetime | None = None


@dataclass(frozen=True)
class ClockSkewRecord:
    """時刻ずれの検知1件（clock_skew_findings）。"""

    device_id: str
    kind: str
    ts: datetime
    """電文の元の ts。"""
    received_at: datetime
    skew_ms: int
    """ts − 受信時刻。正なら機器の時計が進んでいる。"""
    detected_at: datetime


Record = ReadingRecord | ActuatorRecord | EventRecord | DeviceRecord | ClockSkewRecord


@dataclass(frozen=True)
class RawPoint:
    ts: datetime
    value: float
    quality: str
    orig_ts: datetime | None


@dataclass(frozen=True)
class BucketPoint:
    """集約の1区間 [ts, ts + 粒度)。"""

    ts: datetime
    count: int
    sum: float
    min: float | None
    max: float | None
    fault_count: int

    @property
    def mean(self) -> float | None:
        return self.sum / self.count if self.count else None


@dataclass(frozen=True)
class DbStatus:
    ok: bool
    revision: str | None = None
    error: str | None = None
