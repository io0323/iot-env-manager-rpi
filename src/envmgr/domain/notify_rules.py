"""通知の規則（詳細設計 第9章「通知」、共通仕様 第6章）。入出力を持たず、時刻は引数で受ける。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from envmgr.constants import NOTIFY_RETRY_S, NOTIFY_SUPPRESS_MIN

__all__ = [
    "DEVICE_CODES",
    "NOTIFIED_SEVERITIES",
    "PROBLEM_OF",
    "Channel",
    "Message",
    "NotificationKind",
    "NotificationStatus",
    "event_key",
    "event_target",
    "is_suppressed",
    "offline_key",
    "report_key",
    "request_key",
    "retry_at",
]

Channel = Literal["discord", "email", "none"]
NotificationKind = Literal["alert", "recovery", "report", "test"]
NotificationStatus = Literal["pending", "sent", "failed", "off"]
"""off：送り先が1つも設定されていないので、記録だけした。"""

NOTIFIED_SEVERITIES: Final = frozenset({"warning", "critical"})
PROBLEM_OF: Final[dict[str, str]] = {
    "THRESHOLD_CLEARED": "THRESHOLD_EXCEEDED",
    "SENSOR_RECOVERED": "SENSOR_FAULT",
    "INTERLOCK_RELEASED": "INTERLOCK_ACTIVE",
    "UPSTREAM_RESTORED": "UPSTREAM_LOST",
    "DEVICE_ONLINE": "DEVICE_OFFLINE",
    "RULE_CLEARED": "RULE_FIRED",
    "HOST_RESOURCE_NORMAL": "HOST_RESOURCE_HIGH",
}
"""復旧のコード → 対になる異常のコード（共通仕様 第6章の表）。"""


@dataclass(frozen=True)
class Message:
    """送る中身。送り先によらない。"""

    kind: NotificationKind
    dedupe_key: str
    title: str
    body: str


DEVICE_CODES: Final = frozenset({"DEVICE_OFFLINE", "DEVICE_ONLINE", "CLOCK_SKEW"})
"""gw-01 がほかの機器について出す event。対象の機器は detail.device_id（v0.2.9 #66 で必須）。"""


def event_target(
    code: str, channel: str | None = None, detail: dict[str, Any] | None = None
) -> str | None:
    """event の対象（OQ-22 (2)）。DEVICE_CODES は対象の機器、ほかはチャネル。

    チャネルは event の channel（共通仕様 第3章）。無ければ detail の channel（HOST_RESOURCE_HIGH・
    NORMAL は detail に入れる。第6章）。どちらも無ければ None。
    """
    detail = detail or {}
    value = detail.get("device_id") if code in DEVICE_CODES else channel or detail.get("channel")
    return value if isinstance(value, str) and value else None


def event_key(device_id: str, code: str, target: str | None = None) -> str:
    """event:{device_id}:{code}:{対象}。対象が無ければ省く。"""
    key = f"event:{device_id}:{code}"
    return key if target is None else f"{key}:{target}"


def offline_key(device_id: str) -> str:
    return f"offline:{device_id}"


def request_key(target: str, actuator_or_op: str) -> str:
    return f"request:{target}:{actuator_or_op}"


def report_key(kind: str, period: str) -> str:
    return f"report:{kind}:{period}"


def is_suppressed(last: datetime, now: datetime) -> bool:
    """同じ dedupe_key の前の通知から30分たっていないか（ちょうど30分は送る）。"""
    # 時計が戻っても送れなくならないよう、差の大きさで見る
    return abs(now - last) < timedelta(minutes=NOTIFY_SUPPRESS_MIN)


def retry_at(attempts: int, failed_at: datetime) -> datetime | None:
    """attempts 回目の送信に失敗したあとの、次の送信の時刻。再送が尽きたら None。"""
    if attempts > len(NOTIFY_RETRY_S):
        return None
    return failed_at + timedelta(seconds=NOTIFY_RETRY_S[attempts - 1])
