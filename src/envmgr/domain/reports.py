"""レポートの期間（詳細設計 第9章「レポート」、FR-10・11）。入出力を持たず、時刻は引数で受ける。

日付と週の区切りは表示用のタイムゾーン（既定は Asia/Tokyo）。週は月曜に始まる。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Final, Literal, get_args

from iotspec.clock import ensure_utc

from envmgr.constants import REPORT_AT_HOUR, REPORT_CATCH_UP_DAYS

__all__ = ["REPORT_KINDS", "Period", "ReportKind", "due_periods", "period_of"]

ReportKind = Literal["daily", "weekly"]
REPORT_KINDS: Final[tuple[ReportKind, ...]] = get_args(ReportKind)
_DAYS: Final[dict[ReportKind, int]] = {"daily": 1, "weekly": 7}


@dataclass(frozen=True)
class Period:
    """レポート1つの対象 [start, end)。first は最初の日、last は最後の日。"""

    kind: ReportKind
    first: date
    zone: tzinfo

    @property
    def last(self) -> date:
        return self.first + timedelta(days=_DAYS[self.kind] - 1)

    @property
    def start(self) -> datetime:
        return _midnight(self.first, self.zone)

    @property
    def end(self) -> datetime:
        return _midnight(self.last + timedelta(days=1), self.zone)

    @property
    def due_at(self) -> datetime:
        """作る時刻：終わりの日の翌朝6:00。"""
        day = self.last + timedelta(days=1)
        return ensure_utc(datetime.combine(day, time(REPORT_AT_HOUR), self.zone))

    @property
    def days(self) -> list[date]:
        return [self.first + timedelta(days=i) for i in range(_DAYS[self.kind])]

    @property
    def previous(self) -> Period:
        """同じ長さの直前の期間。"""
        return Period(self.kind, self.first - timedelta(days=_DAYS[self.kind]), self.zone)


def _midnight(day: date, zone: tzinfo) -> datetime:
    return ensure_utc(datetime.combine(day, time(), zone))


def period_of(kind: ReportKind, day: date, zone: tzinfo) -> Period:
    """day を含む期間。"""
    return Period(kind, day - timedelta(days=day.weekday() if kind == "weekly" else 0), zone)


def due_periods(now: datetime, zone: tzinfo) -> list[Period]:
    """作る時刻が直近7日の中にある期間（古い順）。"""
    today = now.astimezone(zone).date()
    since = now - timedelta(days=REPORT_CATCH_UP_DAYS)
    found = []
    for back in range(REPORT_CATCH_UP_DAYS + 2, 0, -1):
        last = today - timedelta(days=back)
        for kind in REPORT_KINDS:
            period = period_of(kind, last, zone)
            if period.last == last and since < period.due_at <= now:
                found.append(period)
    return found
