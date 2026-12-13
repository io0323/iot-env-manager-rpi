"""表示用のしきい値と、しきい値超過時間の数え方（詳細設計 第9章「分析」）。

作品03の警報のしきい値とは別のもの。ここの値で通知や操作はしない。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Literal

from envmgr.constants import RETENTION_1M_DAYS

__all__ = [
    "BUCKET_MINUTES",
    "ExceedResolution",
    "Exceeded",
    "Threshold",
    "Thresholds",
    "exceed_resolution",
]


@dataclass(frozen=True)
class Threshold:
    """上限と下限。どちらか片方だけでもよい。"""

    high: float | None = None
    low: float | None = None


type Thresholds = Mapping[tuple[str, str], Threshold]
"""(device_id, channel) → しきい値。"""

ExceedResolution = Literal["1m", "1h"]
BUCKET_MINUTES: Final[dict[ExceedResolution, int]] = {"1m": 1, "1h": 60}


@dataclass(frozen=True)
class Exceeded:
    """平均が上限より大きかった分数と、下限より小さかった分数。しきい値がなければ None。"""

    high_min: int | None
    low_min: int | None


def exceed_resolution(start: datetime, end: datetime, now: datetime) -> ExceedResolution:
    """90日以下は1分平均、それより長い期間は1時間平均で数える。

    1分平均の保持期間（90日）が期間の始まりまで届かないときも、1時間平均にする（考え方は OQ-8）。
    """
    limit = timedelta(days=RETENTION_1M_DAYS)
    return "1m" if end - start <= limit and now - start <= limit else "1h"
