"""期間の分析（詳細設計 第9章「分析」、FR-05）：統計、しきい値超過時間、直前の期間との比較。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from envmgr.domain.stats import Comparison, Resolution, Summary, choose_resolution, compare
from envmgr.domain.thresholds import (
    Exceeded,
    ExceedResolution,
    Threshold,
    Thresholds,
    exceed_resolution,
)
from envmgr.services.ports import Repository

__all__ = ["Analysis", "analyze"]


@dataclass(frozen=True)
class Analysis:
    start: datetime
    end: datetime
    resolution: Resolution
    summary: Summary
    threshold: Threshold | None
    exceeded: Exceeded | None
    """しきい値が設定されていなければ None。"""
    exceed_resolution: ExceedResolution
    previous_start: datetime
    """比べる期間は [previous_start, start)。"""
    previous: Summary
    comparison: Comparison | None
    """どちらかの期間に値がなければ None。"""


async def analyze(
    repository: Repository,
    thresholds: Thresholds,
    device_id: str,
    channel: str,
    start: datetime,
    end: datetime,
    now: datetime,
) -> Analysis:
    used = choose_resolution(start, end, now)
    summary = await repository.summarize(device_id, channel, start, end, used)
    threshold = thresholds.get((device_id, channel))
    counted_by = exceed_resolution(start, end, now)
    exceeded = None
    if threshold is not None:
        exceeded = await repository.exceeded(device_id, channel, start, end, counted_by, threshold)
    previous_start = start - (end - start)
    previous = await repository.summarize(
        device_id, channel, previous_start, start, choose_resolution(previous_start, start, now)
    )
    return Analysis(
        start=start,
        end=end,
        resolution=used,
        summary=summary,
        threshold=threshold,
        exceeded=exceeded,
        exceed_resolution=counted_by,
        previous_start=previous_start,
        previous=previous,
        comparison=compare(summary, previous),
    )
