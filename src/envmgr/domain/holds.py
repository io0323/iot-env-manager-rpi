"""保持の時刻の規則（詳細設計 第6章「保持」、D1）。入出力を持たず、時刻は引数で受ける。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

from envmgr.constants import HOLD_MAX_HOURS

__all__ = ["EndReason", "HoldStatus", "due_renewal", "next_wake", "until_error"]

HoldStatus = Literal["active", "ended"]
EndReason = Literal["released", "expired", "rejected", "failed", "restarted", "superseded"]


def until_error(until: datetime, now: datetime) -> str | None:
    """終わりの時刻の誤り。正しければ None。"""
    if until <= now:
        return "今より後の時刻にする"
    if until - now > timedelta(hours=HOLD_MAX_HOURS):
        return f"{HOLD_MAX_HOURS}時間以内にする"
    return None


def due_renewal(
    started_at: datetime, interval: timedelta, last: int, until: datetime, now: datetime
) -> int | None:
    """時刻 now に送るべき更新の番号 k（予定の時刻は started_at + k × interval）。なければ None。

    last は最後に送った番号（最初の request は 0）。番号は開始時刻から計算するので、送るのが遅れても
    ずれは溜まらない。何回分も遅れたら、たまった分は飛ばして最新の1回だけ送る。
    """
    if now >= until:
        return None
    k = (now - started_at) // interval
    return k if k > last else None


def next_wake(started_at: datetime, interval: timedelta, last: int, until: datetime) -> datetime:
    """次に見るべき時刻：次の更新か、保持の終わり。"""
    return min(started_at + (last + 1) * interval, until)
