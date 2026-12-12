"""グラフの線の規則（詳細設計 第5章・第8章）。入出力を持たない。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from envmgr.constants import LINE_GAP_FACTOR

__all__ = ["Line", "Point", "build_line"]


@dataclass(frozen=True)
class Point:
    ts: datetime
    value: float | None
    fault: bool = False
    """quality: fault。線に入れず、別の色の印にする。"""


@dataclass(frozen=True)
class Line:
    points: list[tuple[datetime, float | None]] = field(default_factory=list)
    """値が None の点で線が切れる。"""
    faults: list[tuple[datetime, float | None]] = field(default_factory=list)


def build_line(points: Iterable[Point], period: timedelta | None) -> Line:
    """時刻順の点から線を作る。

    点の間隔が周期の3倍を超えたら線を切る。period は点の並びの周期（集約なら区間の幅か、チャネルの
    周期の長いほう）。周期が分からなければ（None）間隔では切らない。fault の点でも切る。
    """
    line = Line()
    previous: datetime | None = None
    for point in points:
        if (
            previous is not None
            and period is not None
            and point.ts - previous > LINE_GAP_FACTOR * period
        ):
            line.points.append((previous + period, None))
        if point.fault:
            line.faults.append((point.ts, point.value))
            line.points.append((point.ts, None))
        else:
            line.points.append((point.ts, point.value))
        previous = point.ts
    return line
