"""要求の状態と時刻の規則（詳細設計 第6章、共通仕様 第4章）。入出力を持たず、時刻は引数で受ける。

- pending：応答がなければ5秒ごとに再送（最大3回）。最初の送信から20秒で failed
- accepted：受理から60秒で failed。request/ack を受けた要求は再送しない
- done・failed・rejected：終端
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from iotspec.constants import (
    REQUEST_FINAL_RESULT_TIMEOUT_S,
    REQUEST_MAX_RETRIES,
    REQUEST_RESPONSE_TIMEOUT_S,
)

__all__ = [
    "GATEWAY_TIMEOUT",
    "TERMINAL",
    "Action",
    "Fail",
    "FailureDetail",
    "Origin",
    "Progress",
    "RequestStatus",
    "Send",
    "Wait",
    "next_action",
]

RequestStatus = Literal["pending", "accepted", "done", "failed", "rejected"]
Origin = Literal["manual", "hold", "schedule", "approval"]
TERMINAL: Final[frozenset[RequestStatus]] = frozenset({"done", "failed", "rejected"})

GATEWAY_TIMEOUT: Final = "gateway_timeout"
"""作品04が自分で failed にするときの reason（共通仕様 第4章）。"""
FailureDetail = Literal[
    "no_response", "no_result", "mqtt_disconnected", "gateway_offline", "restarted"
]
"""作品04が自分で failed にしたときの内訳。作品03が返した failed には付けない。

no_response：応答がない。no_result：受理のあと最終結果が来ない。
mqtt_disconnected・gateway_offline：送らなかった。restarted：作品04が再起動した。
"""

_RESPONSE_TIMEOUT = timedelta(seconds=REQUEST_RESPONSE_TIMEOUT_S)
_NO_RESPONSE_AFTER = _RESPONSE_TIMEOUT * (1 + REQUEST_MAX_RETRIES)
_FINAL_RESULT_TIMEOUT = timedelta(seconds=REQUEST_FINAL_RESULT_TIMEOUT_S)


@dataclass(frozen=True)
class Progress:
    """判定に使う、要求の経過。"""

    status: RequestStatus
    attempts: int = 0
    first_sent_at: datetime | None = None
    last_sent_at: datetime | None = None
    accepted_at: datetime | None = None
    resend: bool = True
    """偽なら再送せず、結果だけを期限まで待つ（終わった保持の更新。OQ-13）。"""


@dataclass(frozen=True)
class Send:
    """いま送る（最初の送信か再送）。"""


@dataclass(frozen=True)
class Fail:
    """failed（gateway_timeout）にする。"""

    detail: FailureDetail


@dataclass(frozen=True)
class Wait:
    """until まで待つ。"""

    until: datetime


Action = Send | Fail | Wait


def next_action(state: Progress, now: datetime) -> Action | None:
    """時刻 now にすること。終端の要求なら None。"""
    if state.status in TERMINAL:
        return None
    if state.status == "accepted":
        assert state.accepted_at is not None
        deadline = state.accepted_at + _FINAL_RESULT_TIMEOUT
        return Fail("no_result") if now >= deadline else Wait(deadline)
    if state.first_sent_at is None or state.last_sent_at is None:
        return Send()
    deadline = state.first_sent_at + _NO_RESPONSE_AFTER
    if now >= deadline:
        return Fail("no_response")
    if state.attempts > REQUEST_MAX_RETRIES or not state.resend:
        return Wait(deadline)
    due = state.last_sent_at + _RESPONSE_TIMEOUT
    return Send() if now >= due else Wait(min(due, deadline))
