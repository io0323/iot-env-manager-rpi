"""集約と統計の規則（詳細設計 第5章・第8章）。入出力を持たず、時刻は引数で受ける。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from iotspec.clock import ensure_utc

from envmgr.constants import (
    AGGREGATE_1H_LOOKBACK_H,
    AGGREGATE_1M_LOOKBACK_MIN,
    AUTO_1M_MAX_H,
    AUTO_RAW_MAX_H,
    RETENTION_1M_DAYS,
    RETENTION_RAW_DAYS,
)

__all__ = [
    "Comparison",
    "Resolution",
    "Summary",
    "catch_up_hours_from",
    "catch_up_minutes_from",
    "choose_resolution",
    "compare",
    "hour_window",
    "minute_window",
]

Resolution = Literal["raw", "1m", "1h"]


@dataclass(frozen=True)
class Summary:
    """期間の合計。fault の値は count・sum・sumsq・min・max に入れず、fault_count に数える。"""

    count: int = 0
    sum: float = 0.0
    sumsq: float = 0.0
    min: float | None = None
    max: float | None = None
    fault_count: int = 0

    @property
    def mean(self) -> float | None:
        return self.sum / self.count if self.count else None

    @property
    def stddev(self) -> float | None:
        """母標準偏差 sqrt(sumsq / count − 平均²)。丸めで負になったら 0 とする。"""
        mean = self.mean
        if mean is None:
            return None
        return math.sqrt(max(0.0, self.sumsq / self.count - mean * mean))


@dataclass(frozen=True)
class Comparison:
    """直前の期間との差（前日比・前週比）。"""

    diff: float
    """平均の差（いまの期間 − 前の期間）。"""
    rate: float | None
    """変化率（差 ÷ 前の期間の平均の大きさ）。前の平均が0なら None。"""


def compare(current: Summary, previous: Summary) -> Comparison | None:
    """どちらかに値がなければ None。"""
    if current.mean is None or previous.mean is None:
        return None
    diff = current.mean - previous.mean
    return Comparison(diff, diff / abs(previous.mean) if previous.mean else None)


def choose_resolution(start: datetime, end: datetime, now: datetime) -> Resolution:
    """resolution=auto の規則。

    期間の長さで決める（6時間以下 raw、48時間以下 1m、それより長ければ 1h）。その粒度の保持期間が
    期間の始まりまで届かなければ、届く粒度まで上げる（OQ-8）。1h より粗い粒度はない。
    """
    span, age = end - start, now - start
    if span <= timedelta(hours=AUTO_RAW_MAX_H) and age <= timedelta(days=RETENTION_RAW_DAYS):
        return "raw"
    if span <= timedelta(hours=AUTO_1M_MAX_H) and age <= timedelta(days=RETENTION_1M_DAYS):
        return "1m"
    return "1h"


def minute_window(now: datetime) -> tuple[datetime, datetime]:
    """1分集約の対象：いまの分を含まない、直前の10分 [start, end)。"""
    end = ensure_utc(now).replace(second=0, microsecond=0)
    return end - timedelta(minutes=AGGREGATE_1M_LOOKBACK_MIN), end


def hour_window(now: datetime) -> tuple[datetime, datetime]:
    """1時間集約の対象：いまの時を含まない、直前の2時間 [start, end)。"""
    end = ensure_utc(now).replace(minute=0, second=0, microsecond=0)
    return end - timedelta(hours=AGGREGATE_1H_LOOKBACK_H), end


def catch_up_minutes_from(last: datetime | None, now: datetime) -> datetime:
    """起動時の1分集約の集計し直しの始まり（OQ-7）。last は readings_1m の最後の区間の始まり。

    最後の区間の10分前から。集約が1つもなければ raw の保持期間（7日）の始まりから。保持期間より前は
    raw が一部だけ消えていることがあるので除き、途中で切れる分も避ける（分の区切りに切り上げる）。
    """
    limit = ensure_utc(now) - timedelta(days=RETENTION_RAW_DAYS)
    floor = limit.replace(second=0, microsecond=0)
    oldest = floor if floor == limit else floor + timedelta(minutes=1)
    if last is None:
        return oldest
    return max(oldest, last - timedelta(minutes=AGGREGATE_1M_LOOKBACK_MIN))


def catch_up_hours_from(last: datetime | None, first_minute: datetime | None) -> datetime | None:
    """起動時の1時間集約の集計し直しの始まり（OQ-7）。last は readings_1h の最後の区間の始まり。

    最後の区間の2時間前から。1つもなければ readings_1m の最初の区間から（それも無ければ None）。
    """
    if last is not None:
        return last - timedelta(hours=AGGREGATE_1H_LOOKBACK_H)
    return None if first_minute is None else first_minute.replace(minute=0)
