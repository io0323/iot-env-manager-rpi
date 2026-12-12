"""スケジュールの定義の入力（詳細設計 第7章「定義」）。API の JSON と画面のフォームで使う。"""

from __future__ import annotations

from datetime import time
from typing import Annotated, Literal, Self

from iotspec.constants import LEASE_MIN_S
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

from envmgr.constants import PULSE_DURATION_MAX_S, SCHEDULE_NAME_MAX, SCHEDULE_SKIP_IF_MAX
from envmgr.domain.schedules import (
    DAYS,
    Action,
    Condition,
    Day,
    Definition,
    Operator,
    Trigger,
)

__all__ = ["SCHEDULE_IN", "PulseIn", "ScheduleIn", "WindowIn"]

ClockTime = Annotated[
    str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$", description="HH:MM（Asia/Tokyo）")
]
Id = Annotated[str, Field(min_length=1, max_length=64)]
Level = Annotated[int, Field(strict=True, ge=0, le=1000, description="出力 0〜1000‰")]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Trigger(_Input):
    days: list[Day] = Field(min_length=1, description="曜日。順序は問わない")

    @field_validator("days")
    @classmethod
    def _in_order(cls, value: list[Day]) -> list[Day]:
        if len(set(value)) != len(value):
            raise ValueError("同じ曜日が2つある")
        return sorted(value, key=DAYS.index)


class PulseTrigger(_Trigger):
    at: ClockTime


class WindowTrigger(_Trigger):
    start: ClockTime
    end: ClockTime = Field(description="HH:MM（Asia/Tokyo）。start より後。日をまたがない")

    @model_validator(mode="after")
    def _order(self) -> Self:
        if self.start >= self.end:
            raise ValueError("start は end より前にする（日をまたがない）")
        return self


class WindowAction(_Input):
    target: Id
    actuator: Id
    level: Level


class PulseAction(WindowAction):
    duration_s: int = Field(
        strict=True, ge=LEASE_MIN_S, le=PULSE_DURATION_MAX_S, description="動かす秒数（= lease_s）"
    )


class ConditionIn(_Input):
    device: Id
    channel: Id
    op: Operator
    value: float = Field(allow_inf_nan=False)


class _Schedule(_Input):
    name: str = Field(min_length=1, max_length=SCHEDULE_NAME_MAX)
    enabled: bool = Field(default=True, strict=True)
    skip_if: list[ConditionIn] = Field(
        default=[],
        max_length=SCHEDULE_SKIP_IF_MAX,
        description="実行直前の最新値が当てはまれば見送る。組み合わせ方が未決のため、いまは1つまで",
    )

    @property
    def conditions(self) -> tuple[Condition, ...]:
        return tuple(Condition(c.device, c.channel, c.op, c.value) for c in self.skip_if)


class PulseIn(_Schedule):
    """単発：決まった時刻に duration_s 秒だけ動かす。"""

    mode: Literal["pulse"]
    trigger: PulseTrigger
    action: PulseAction

    def definition(self) -> Definition:
        t, a = self.trigger, self.action
        return Definition(
            self.name,
            self.enabled,
            self.mode,
            Trigger(tuple(t.days), time.fromisoformat(t.at)),
            Action(a.target, a.actuator, a.level, a.duration_s),
            self.conditions,
        )


class WindowIn(_Schedule):
    """区間：start から end まで保つ（20秒ごとに要求を送り直す）。"""

    mode: Literal["window"]
    trigger: WindowTrigger
    action: WindowAction

    def definition(self) -> Definition:
        t, a = self.trigger, self.action
        return Definition(
            self.name,
            self.enabled,
            self.mode,
            Trigger(tuple(t.days), time.fromisoformat(t.start), time.fromisoformat(t.end)),
            Action(a.target, a.actuator, a.level),
            self.conditions,
        )


ScheduleIn = Annotated[PulseIn | WindowIn, Field(discriminator="mode")]
SCHEDULE_IN: TypeAdapter[PulseIn | WindowIn] = TypeAdapter(ScheduleIn)
