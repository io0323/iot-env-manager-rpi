"""DeviceRegistry：機器ごとのメモリ上の状態（詳細設計 第2章・第4章）。

- status（online・offline・不明。bridged_by の扱いを含む）、boot_id、mode、bridged_by
- channels の period_ms（state から。まだ無ければプロファイル）
- 最新値（遅延到着では更新しない）、telemetry の device_state
- actuators の level・owner（telemetry から）と min・max・max_on_s（state から）

- stale（更新停止）：Maintenance が5秒ごとに check_stale を呼ぶ。新しい値を受けたら解ける

保存は DbWriter が行う。起動時に restore で前回までの保存内容を読み戻す
（MQTT が切れていても表示できるように）。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from iotspec.envelope import Envelope
from iotspec.quality import is_stale

from envmgr.adapters.profiles import ProfileStore
from envmgr.services import records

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
    stale: set[str] = field(default_factory=set)
    """更新停止と判定したチャネル。"""
    last_state_at: datetime | None = None
    last_seen_at: datetime | None = None
    offline_since: datetime | None = None
    """offline になってからの時刻。接続し直して同じ state を受け直しても変えない。"""


class DeviceRegistry:
    def __init__(self, profiles: ProfileStore) -> None:
        self._profiles = profiles
        self._devices: dict[str, DeviceRecord] = {}
        self.stale_transitions = 0
        """チャネルが stale に変わった回数（起動からの累積）。"""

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

    def unit(self, device_id: str, channel: str) -> str:
        """チャネルの単位。最後に受けた値のものを優先し、なければプロファイル。分からなければ空。"""
        record = self._devices.get(device_id)
        if record is not None and channel in record.latest:
            return record.latest[channel].unit
        return self._profiles.unit(device_id, channel) or ""

    def is_stale(
        self, device_id: str, channel: str, last_update: datetime, now: datetime
    ) -> bool | None:
        """最終更新から周期の3倍を超えたか。周期が分からなければ None（判定しない）。"""
        period = self.period_ms(device_id, channel)
        return None if period is None else is_stale(last_update, period, now)

    # ------------------------------------------------------------ 更新

    def restore(
        self,
        devices: Iterable[records.DeviceRecord],
        readings: Iterable[records.ReadingRecord],
        actuators: Iterable[records.ActuatorRecord],
        now: datetime,
    ) -> None:
        """前回までに保存した状態を読み戻す。すでに止まっているチャネルは切り替わりに数えない。"""
        for row in devices:
            record = self._record(row.device_id)
            record.state_status = row.status
            record.boot_id = row.boot_id
            record.mode = row.mode
            record.bridged_by = row.bridged_by
            record.fw_version = row.fw_version
            record.last_state_at = row.last_state_at
            record.last_seen_at = row.last_seen_at
            record.offline_since = row.last_state_at if row.status == "offline" else None
            self._apply_specs(record, row.channels, row.actuators)
        for r in readings:
            self._record(r.device_id).latest[r.channel] = LatestReading(
                value=r.value, unit=r.unit, quality=r.quality, ts=r.ts, received_at=r.received_at
            )
        for a in actuators:
            self._record(a.device_id).actuators[a.actuator_id] = ActuatorOutput(
                level=a.level, owner=a.owner, ts=a.ts
            )
        self._mark_stale(now)

    def check_stale(self, now: datetime) -> int:
        """stale の判定（第4章。Maintenance が5秒ごとに呼ぶ）。stale に変わった数を返す。"""
        changed = self._mark_stale(now)
        self.stale_transitions += changed
        return changed

    def _mark_stale(self, now: datetime) -> int:
        changed = 0
        for record in self._devices.values():
            for channel, latest in record.latest.items():
                if self.is_stale(record.device_id, channel, latest.received_at, now):
                    if channel not in record.stale:
                        record.stale.add(channel)
                        changed += 1
                else:
                    record.stale.discard(channel)
        return changed

    def _record(self, device_id: str) -> DeviceRecord:
        record = self._devices.get(device_id)
        if record is None:
            record = self._devices[device_id] = DeviceRecord(device_id)
        return record

    def note_seen(self, envelope: Envelope, received_at: datetime) -> None:
        self._record(envelope.device_id).last_seen_at = received_at

    def apply_system_mode(self, device_id: str, mode: str) -> None:
        """SYSTEM_MODE_CHANGED（共通仕様 第6章）。次の state を待たずにモードの表示を変える。"""
        self._record(device_id).mode = mode

    def apply_state(self, envelope: Envelope, received_at: datetime) -> None:
        payload = envelope.payload
        record = self._record(envelope.device_id)
        record.state_status = str(payload["status"])
        if record.state_status != "offline":
            record.offline_since = None
        elif record.offline_since is None:
            record.offline_since = received_at
        record.boot_id = envelope.boot_id
        record.mode = str(payload["mode"])
        record.fw_version = str(payload["fw_version"])
        bridged_by = payload.get("bridged_by")
        record.bridged_by = None if bridged_by is None else str(bridged_by)
        self._apply_specs(record, payload.get("channels", []), payload.get("actuators", []))
        record.last_state_at = received_at
        record.last_seen_at = received_at

    @staticmethod
    def _apply_specs(
        record: DeviceRecord, channels: list[dict[str, Any]], actuators: list[dict[str, Any]]
    ) -> None:
        record.channel_periods = {str(c["channel"]): int(c["period_ms"]) for c in channels}
        record.actuator_specs = {
            str(a["id"]): ActuatorSpec(
                float(a["min"]),
                float(a["max"]),
                None if a.get("max_on_s") is None else float(a["max_on_s"]),
            )
            for a in actuators
        }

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
            record.stale.discard(channel)
        for actuator in payload.get("actuators", []):
            owner = actuator.get("owner")
            record.actuators[str(actuator["id"])] = ActuatorOutput(
                level=int(actuator["level"]),
                owner=None if owner is None else str(owner),
                ts=envelope.ts,
            )
        if "device_state" in payload:
            record.device_state = str(payload["device_state"])
