"""取り込みから保存へ渡す記録と、保存から読む行。時刻は UTC の aware datetime。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from iotspec.clock import format_ts

from envmgr.domain.access import Role
from envmgr.domain.holds import EndReason, HoldStatus
from envmgr.domain.notify_rules import Channel, NotificationKind, NotificationStatus
from envmgr.domain.reports import ReportKind
from envmgr.domain.requests import FailureDetail, Origin, Progress, RequestStatus
from envmgr.domain.schedules import Action, Definition, RunDetail, RunResult

__all__ = [
    "ActuatorRecord",
    "BucketPoint",
    "ClockSkewRecord",
    "DbStatus",
    "DeviceRecord",
    "DroppedTotal",
    "EventRecord",
    "HoldRecord",
    "NotificationRecord",
    "RawPoint",
    "ReadingRecord",
    "Record",
    "ReportRecord",
    "RequestRecord",
    "ScheduleRecord",
    "ScheduleRunRecord",
    "TokenRecord",
    "UserRecord",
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


@dataclass(frozen=True)
class DroppedTotal:
    """DATA_DROPPED の件数を、発行元と source ごとに足したもの（v0.2.9 #69）。

    知らせそのものが失われることがあるので、count は「少なくともこの件数」。
    """

    device_id: str
    source: str
    count: int
    last_at: datetime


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


@dataclass(frozen=True)
class RequestRecord:
    """要求1件（requests）。"""

    request_id: str
    origin: Origin
    kind: str
    target: str
    op: str
    args: dict[str, Any] | None
    lease_s: int | None
    created_at: datetime
    created_by: str
    hold_id: int | None = None
    schedule_id: int | None = None
    planned_at: datetime | None = None
    status: RequestStatus = "pending"
    reason: str | None = None
    detail: FailureDetail | None = None
    """作品04が自分で failed にしたときの内訳。"""
    cmd_id: str | None = None
    attempts: int = 0
    first_sent_at: datetime | None = None
    last_sent_at: datetime | None = None
    accepted_at: datetime | None = None
    finished_at: datetime | None = None
    late_status: RequestStatus | None = None
    """自分で failed にしたあとで届いた、作品03の結果。"""
    limited: bool | None = None
    """done のとき、安全制約で丸められたか。None は分からない（v0.2.9 #67）。失敗ではない。"""
    applied: dict[str, Any] | None = None
    """実際に適用された値（例 {"level": 800}）。"""

    @property
    def progress(self) -> Progress:
        return Progress(
            self.status, self.attempts, self.first_sent_at, self.last_sent_at, self.accepted_at
        )

    def payload(self) -> dict[str, Any]:
        """request の payload。再送でも同じ中身になる。"""
        payload: dict[str, Any] = {
            "request_id": self.request_id,
            "kind": self.kind,
            "target": self.target,
            "op": self.op,
        }
        if self.args is not None:
            payload["args"] = self.args
        if self.lease_s is not None:
            payload["lease_s"] = self.lease_s
        if self.schedule_id is not None and self.planned_at is not None:
            payload["schedule"] = {"id": self.schedule_id, "planned_at": format_ts(self.planned_at)}
        return payload


@dataclass(frozen=True)
class HoldRecord:
    """保持1件（holds）。"""

    id: int
    target: str
    actuator_id: str
    level: int
    lease_s: int
    started_at: datetime
    until: datetime
    created_by: str
    status: HoldStatus = "active"
    end_reason: EndReason | None = None
    ended_at: datetime | None = None


@dataclass(frozen=True)
class ScheduleRecord:
    """スケジュール1件（schedules）。"""

    id: int
    definition: Definition
    updated_at: datetime


@dataclass(frozen=True)
class ScheduleRunRecord:
    """予定1回の実行（schedule_runs）。action はそのときの内容。"""

    id: int
    schedule_id: int
    planned_at: datetime
    action: Action
    result: RunResult
    request_id: str | None = None
    detail: RunDetail | None = None
    ends_at: datetime | None = None
    ended_at: datetime | None = None
    renewals: int = 0
    """window の送り直し（k ≥ 1）の件数。"""
    renewals_failed: int = 0
    """そのうち failed・rejected の件数。"""


@dataclass(frozen=True)
class NotificationRecord:
    """通知1件の、送り先1つ分（notifications）。"""

    id: int | None
    """None は、まだ記録していないか、記録できなかったもの。"""
    channel: Channel
    dedupe_key: str
    kind: NotificationKind
    title: str
    body: str
    created_at: datetime
    status: NotificationStatus = "pending"
    attempts: int = 0
    sent_at: datetime | None = None


@dataclass(frozen=True)
class ReportRecord:
    """作ったレポート（reports）。期間は [period_start, period_end)。"""

    id: int
    kind: ReportKind
    period_start: datetime
    period_end: datetime
    path: str
    created_at: datetime


@dataclass(frozen=True)
class TokenRecord:
    """API トークン（api_tokens）。平文もハッシュも持たない。"""

    id: int
    name: str
    role: Role
    created_at: datetime


@dataclass(frozen=True)
class UserRecord:
    name: str
    role: Role
    password_hash: str
