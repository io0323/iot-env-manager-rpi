"""スケジュールの定義と時刻の規則（詳細設計 第7章）。入出力を持たず、時刻は引数で受ける。

- pulse：決まった時刻に、duration_s だけ動かす
- window：start から end まで保つ。20秒ごとに request を送り直す
- 予定時刻は APScheduler の CronTrigger で計算する（発火には使わない）。分の初めちょうどの UTC
"""

from __future__ import annotations

import operator
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from typing import Any, Final, Literal, get_args

from apscheduler.triggers.cron import CronTrigger
from iotspec.clock import ensure_utc
from iotspec.constants import LEASE_RENEW_DIVISOR

from envmgr.constants import PULSE_GRACE_S, SCHEDULE_LEASE_S

__all__ = [
    "DAYS",
    "RENEW_EVERY",
    "Action",
    "Condition",
    "Day",
    "Definition",
    "Mode",
    "Occurrence",
    "Operator",
    "RunDetail",
    "RunResult",
    "Trigger",
    "current_window",
    "is_missed",
    "next_grid",
    "next_occurrence",
]

Mode = Literal["pulse", "window"]
Day = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAYS: Final[tuple[Day, ...]] = get_args(Day)
Operator = Literal[">=", "<=", ">", "<"]
_OPERATORS: Final[dict[str, Callable[[float, float], bool]]] = {
    ">=": operator.ge,
    "<=": operator.le,
    ">": operator.gt,
    "<": operator.lt,
}

RunResult = Literal["sent", "done", "failed", "rejected", "skipped", "resumed"]
"""sent：結果を待っている。resumed：区間の途中から始めた（k=0 は送っていない）。"""
RunDetail = str
"""skipped なら skip_if・missed。failed・rejected なら要求の detail か reason。"""

RENEW_EVERY: Final = timedelta(seconds=SCHEDULE_LEASE_S / LEASE_RENEW_DIVISOR)


@dataclass(frozen=True)
class Trigger:
    """曜日と時刻（表示用のタイムゾーン）。end があるのは window だけ。"""

    days: tuple[Day, ...]
    start: time
    end: time | None = None

    def to_json(self) -> dict[str, Any]:
        days = {"days": list(self.days)}
        if self.end is None:
            return {**days, "at": f"{self.start:%H:%M}"}
        return {**days, "start": f"{self.start:%H:%M}", "end": f"{self.end:%H:%M}"}

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> Trigger:
        end = value.get("end")
        return cls(
            tuple(value["days"]),
            time.fromisoformat(value["start"] if end else value["at"]),
            time.fromisoformat(end) if end else None,
        )


@dataclass(frozen=True)
class Action:
    """出力への操作。duration_s があるのは pulse だけ。"""

    target: str
    actuator: str
    level: int
    duration_s: int | None = None

    @property
    def lease_s(self) -> int:
        return SCHEDULE_LEASE_S if self.duration_s is None else self.duration_s

    def to_json(self) -> dict[str, Any]:
        value = {"target": self.target, "actuator": self.actuator, "level": self.level}
        return value if self.duration_s is None else {**value, "duration_s": self.duration_s}

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> Action:
        return cls(**value)


@dataclass(frozen=True)
class Condition:
    """skip_if の条件1つ。"""

    device: str
    channel: str
    op: Operator
    value: float

    def holds(self, measured: float) -> bool:
        return _OPERATORS[self.op](measured, self.value)

    def to_json(self) -> dict[str, Any]:
        return {
            "device": self.device,
            "channel": self.channel,
            "op": self.op,
            "value": self.value,
        }


@dataclass(frozen=True)
class Definition:
    name: str
    enabled: bool
    mode: Mode
    trigger: Trigger
    action: Action
    skip_if: tuple[Condition, ...] = ()


@dataclass(frozen=True)
class Occurrence:
    """予定1回。end があるのは window だけ。"""

    start: datetime
    end: datetime | None = None


def _occurrence(trigger: Trigger, local_start: datetime) -> Occurrence:
    end = None
    if trigger.end is not None:
        end = ensure_utc(local_start.replace(hour=trigger.end.hour, minute=trigger.end.minute))
    return Occurrence(ensure_utc(local_start), end)


def next_occurrence(trigger: Trigger, after: datetime, zone: tzinfo) -> Occurrence:
    """after より後に始まる最初の予定。"""
    cron = CronTrigger(
        day_of_week=",".join(trigger.days),
        hour=trigger.start.hour,
        minute=trigger.start.minute,
        second=0,
        timezone=zone,
    )
    found = cron.get_next_fire_time(None, after + timedelta(microseconds=1))
    assert found is not None  # 曜日が1つ以上あるので、必ず次がある
    return _occurrence(trigger, found)


def current_window(trigger: Trigger, now: datetime, zone: tzinfo) -> Occurrence | None:
    """now を含む区間 [start, end)。日をまたがないので、今日の分だけを見る。"""
    local = now.astimezone(zone)
    if DAYS[local.weekday()] not in trigger.days:
        return None
    start = local.replace(
        hour=trigger.start.hour, minute=trigger.start.minute, second=0, microsecond=0
    )
    found = _occurrence(trigger, start)
    return found if found.end is not None and found.start <= now < found.end else None


def is_missed(planned_at: datetime, now: datetime) -> bool:
    """pulse の予定時刻から60秒を過ぎたか（ちょうど60秒は実行する）。"""
    return now - planned_at > timedelta(seconds=PULSE_GRACE_S)


def next_grid(start: datetime, now: datetime) -> int:
    """start + k×20秒 が now 以後になる最小の k。"""
    return -((start - now) // RENEW_EVERY)
