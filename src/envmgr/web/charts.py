"""/charts の部品：選べるチャネルの一覧と、期間・粒度に応じた線のデータ（詳細設計 第8章）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from envmgr.domain.series import Line, Point, build_line
from envmgr.domain.stats import Resolution, choose_resolution
from envmgr.lifecycle import Container

__all__ = ["MAX_SERIES", "RANGES", "SeriesKey", "available_series", "chart_data", "sparklines"]

MAX_SERIES: Final = 8
"""一度に重ねるチャネルの上限（見分けられる色の数）。"""
RANGES: Final[dict[str, tuple[str, timedelta]]] = {
    "1h": ("1時間", timedelta(hours=1)),
    "24h": ("24時間", timedelta(hours=24)),
    "7d": ("7日", timedelta(days=7)),
    "30d": ("30日", timedelta(days=30)),
}
_BUCKET_WIDTH: Final[dict[Resolution, timedelta]] = {
    "raw": timedelta(0),
    "1m": timedelta(minutes=1),
    "1h": timedelta(hours=1),
}


@dataclass(frozen=True)
class SeriesKey:
    device_id: str
    channel: str
    unit: str

    @property
    def id(self) -> str:
        return f"{self.device_id}/{self.channel}"


async def available_series(container: Container) -> list[SeriesKey]:
    """値を受けたことのあるチャネル。"""
    return [
        SeriesKey(r.device_id, r.channel, r.unit)
        for r in await container.repository.latest_readings()
    ]


async def _line(
    container: Container, key: SeriesKey, start: datetime, end: datetime, used: Resolution
) -> Line:
    repository = container.repository
    period_ms = container.registry.period_ms(key.device_id, key.channel)
    period = None if period_ms is None else timedelta(milliseconds=period_ms)
    if used == "raw":
        raw = await repository.raw_points(key.device_id, key.channel, start, end)
        return build_line((Point(p.ts, p.value, p.quality == "fault") for p in raw), period)
    buckets = await repository.bucket_points(key.device_id, key.channel, start, end, used)
    width = _BUCKET_WIDTH[used]
    line = build_line(
        (Point(b.ts, b.mean) for b in buckets), width if period is None else max(width, period)
    )
    # 集約には fault の値そのものは残らない。fault を含む区間を、平均があればその位置に示す
    line.faults.extend((b.ts, b.mean) for b in buckets if b.fault_count and b.mean is not None)
    return line


def _local(container: Container) -> Callable[[datetime], str]:
    """Plotly に渡す時刻（表示用のタイムゾーン）。"""
    zone = container.settings.tzinfo
    return lambda ts: ts.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


async def sparklines(container: Container) -> dict[str, Any]:
    """最新値カードの小グラフ：直近24時間の1分集約（基本設計 第5章）。"""
    end = container.clock.now()
    start = end - RANGES["24h"][1]
    local = _local(container)
    series = {}
    for key in await available_series(container):
        line = await _line(container, key, start, end, "1m")
        series[key.id] = {
            "x": [local(ts) for ts, _ in line.points],
            "y": [value for _, value in line.points],
        }
    return {"from": local(start), "to": local(end), "series": series}


async def chart_data(
    container: Container, keys: list[SeriesKey], start: datetime, end: datetime
) -> dict[str, Any]:
    """粒度は /api/v1/readings の auto と同じ規則。時刻は表示用のタイムゾーンで返す。"""
    used = choose_resolution(start, end, container.clock.now())
    local = _local(container)
    series = []
    for key in keys:
        line = await _line(container, key, start, end, used)
        summary = await container.repository.summarize(key.device_id, key.channel, start, end, used)
        series.append(
            {
                "id": key.id,
                "unit": key.unit,
                "x": [local(ts) for ts, _ in line.points],
                "y": [value for _, value in line.points],
                "fault_x": [local(ts) for ts, _ in line.faults],
                "fault_y": [value for _, value in line.faults],
                "count": summary.count,
                "fault_count": summary.fault_count,
                "mean": summary.mean,
                "min": summary.min,
                "max": summary.max,
            }
        )
    return {
        "from": local(start),
        "to": local(end),
        "resolution": used,
        "series": series,
    }
