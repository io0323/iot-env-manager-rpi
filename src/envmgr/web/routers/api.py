"""参照 API（/api/v1、詳細設計 第8章）。すべて viewer 以上。

時刻の入力はタイムゾーン付き ISO 8601、出力は UTC の ISO 8601（末尾 Z）。期間は [from, to)。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from iotspec.clock import ensure_utc, format_ts
from pydantic import AwareDatetime, BaseModel, Field

from envmgr.constants import API_PREFIX, PAGE_LIMIT_MAX
from envmgr.domain.reports import ReportKind
from envmgr.domain.stats import Resolution, choose_resolution
from envmgr.domain.thresholds import ExceedResolution
from envmgr.lifecycle import Container
from envmgr.services.analytics import analyze
from envmgr.services.records import ClockSkewRecord
from envmgr.web.auth import container_of, require_role
from envmgr.web.cursor import RowId, decode_cursor, encode_cursor
from envmgr.web.problems import ProblemError
from envmgr.web.reports import report_response

__all__ = ["router"]

router = APIRouter(prefix=API_PREFIX, dependencies=[Depends(require_role("viewer"))])

ContainerDep = Annotated[Container, Depends(container_of)]
Name = Annotated[str, Query(min_length=1, max_length=64)]


# ---------------------------------------------------------------- 応答の形


class ClockSkewOut(BaseModel):
    detected_at: str
    skew_ms: int = Field(description="ts − 受信時刻。正なら機器の時計が進んでいる")
    kind: str


class ChannelOut(BaseModel):
    channel: str
    unit: str
    period_ms: int


class DeviceOut(BaseModel):
    device_id: str
    status: Literal["online", "offline", "unknown"]
    mode: str | None
    boot_id: str | None
    bridged_by: str | None
    fw_version: str | None
    device_state: str | None
    channels: list[ChannelOut]
    last_state_at: str | None
    last_seen_at: str | None
    last_clock_skew: ClockSkewOut | None


class DevicesOut(BaseModel):
    items: list[DeviceOut]


class LatestReadingOut(BaseModel):
    device_id: str
    channel: str
    value: float
    unit: str
    quality: str
    ts: str
    received_at: str
    stale: bool | None = Field(description="更新停止か。周期が分からなければ null")
    device_status: Literal["online", "offline", "unknown"]


class LatestReadingsOut(BaseModel):
    items: list[LatestReadingOut]


class RawPointOut(BaseModel):
    ts: str
    value: float
    quality: str
    orig_ts: str | None


class BucketPointOut(BaseModel):
    ts: str = Field(description="区間の始まり")
    mean: float | None
    min: float | None
    max: float | None
    count: int
    fault_count: int


class ReadingsOut(BaseModel):
    device: str
    channel: str
    from_: str = Field(serialization_alias="from")
    to: str
    resolution: Resolution
    points: list[RawPointOut] | list[BucketPointOut]


class ExceededOut(BaseModel):
    """表示用しきい値（APP04_THRESHOLDS_FILE）を超えていた時間。"""

    high: float | None
    low: float | None
    high_min: int | None = Field(description="平均が high より大きかった分数")
    low_min: int | None = Field(description="平均が low より小さかった分数")
    resolution: ExceedResolution = Field(
        description="数えるのに使った平均。1m は1分平均、1h は1時間平均（90日を超える期間）"
    )


class PreviousOut(BaseModel):
    """同じ長さの直前の期間との比較（前日比・前週比）。"""

    from_: str = Field(serialization_alias="from")
    to: str
    mean: float | None
    diff: float | None = Field(description="平均の差（この期間 − 直前の期間）")
    rate: float | None = Field(description="変化率（差 ÷ 直前の平均の大きさ）。0.1 は 10%")


class StatsOut(BaseModel):
    device: str
    channel: str
    from_: str = Field(serialization_alias="from")
    to: str
    resolution: Resolution
    mean: float | None
    min: float | None
    max: float | None
    stddev: float | None = Field(description="母標準偏差")
    count: int = Field(description="fault を除いた件数")
    fault_count: int
    exceeded: ExceededOut | None = Field(description="しきい値が設定されていなければ null")
    previous: PreviousOut


class ReportOut(BaseModel):
    id: int
    kind: ReportKind
    period_start: str = Field(description="期間は [period_start, period_end)")
    period_end: str
    created_at: str


class ReportsOut(BaseModel):
    items: list[ReportOut]
    next_cursor: str | None


class EventOut(BaseModel):
    msg_id: str
    device_id: str
    boot_id: str
    seq: int
    code: str
    severity: str
    message: str | None
    channel: str | None
    value: float | None
    detail: dict[str, Any] | None
    ts: str
    orig_ts: str | None
    received_at: str


class EventsOut(BaseModel):
    items: list[EventOut]
    next_cursor: str | None


class NotificationOut(BaseModel):
    id: int
    channel: Literal["discord", "email", "none"] = Field(
        description="none は送り先が設定されていないので記録だけしたもの"
    )
    dedupe_key: str
    kind: Literal["alert", "recovery", "report", "test"]
    title: str
    body: str
    status: Literal["pending", "sent", "failed", "off"]
    attempts: int = Field(description="送信を試みた回数")
    created_at: str
    sent_at: str | None


class NotificationsOut(BaseModel):
    items: list[NotificationOut]
    next_cursor: str | None


# ---------------------------------------------------------------- 入力


def _ts(value: datetime | None) -> str | None:
    return None if value is None else format_ts(value)


class Period:
    """from・to（どちらも必須、from < to）。"""

    def __init__(
        self,
        from_: Annotated[AwareDatetime, Query(alias="from")],
        to: Annotated[AwareDatetime, Query()],
    ) -> None:
        self.start, self.end = ensure_utc(from_), ensure_utc(to)
        _check_order(self.start, self.end)


def _check_order(start: datetime | None, end: datetime | None) -> None:
    if start is not None and end is not None and start >= end:
        raise ProblemError(
            422,
            "入力に誤りがある",
            errors=[{"in": "query", "name": "from", "reason": "from は to より前にする"}],
        )


# ---------------------------------------------------------------- エンドポイント


@router.get("/openapi.json", include_in_schema=False)
async def openapi(request: Request) -> dict[str, Any]:
    schema: dict[str, Any] = request.app.openapi()
    return schema


@router.get("/devices")
async def devices(container: ContainerDep) -> DevicesOut:
    """機器の一覧と生存状態、最後の時刻ずれ（clock_skew_findings から）。"""
    skews: dict[str, ClockSkewRecord] = {
        s.device_id: s for s in await container.repository.last_clock_skews()
    }
    items = []
    for row in await container.repository.devices():
        live = container.registry.get(row.device_id)
        skew = skews.get(row.device_id)
        items.append(
            DeviceOut(
                device_id=row.device_id,
                status=container.registry.status(row.device_id),
                mode=row.mode,
                boot_id=row.boot_id,
                bridged_by=row.bridged_by,
                fw_version=row.fw_version,
                device_state=None if live is None else live.device_state,
                channels=[
                    ChannelOut(channel=c["channel"], unit=c["unit"], period_ms=c["period_ms"])
                    for c in row.channels
                ],
                last_state_at=_ts(row.last_state_at),
                last_seen_at=_ts(row.last_seen_at),
                last_clock_skew=None
                if skew is None
                else ClockSkewOut(
                    detected_at=format_ts(skew.detected_at), skew_ms=skew.skew_ms, kind=skew.kind
                ),
            )
        )
    return DevicesOut(items=items)


@router.get("/readings/latest")
async def latest_readings(container: ContainerDep) -> LatestReadingsOut:
    now, registry = container.clock.now(), container.registry
    return LatestReadingsOut(
        items=[
            LatestReadingOut(
                device_id=r.device_id,
                channel=r.channel,
                value=r.value,
                unit=r.unit,
                quality=r.quality,
                ts=format_ts(r.ts),
                received_at=format_ts(r.received_at),
                stale=registry.is_stale(r.device_id, r.channel, r.received_at, now),
                device_status=registry.status(r.device_id),
            )
            for r in await container.repository.latest_readings()
        ]
    )


@router.get("/readings")
async def readings(
    container: ContainerDep,
    device: Name,
    channel: Name,
    period: Annotated[Period, Depends()],
    resolution: Annotated[Literal["raw", "1m", "1h", "auto"], Query()] = "auto",
) -> ReadingsOut:
    """時系列。auto は 6時間以下 raw、48時間以下 1m、それより長ければ 1h。

    その粒度の保持期間（raw 7日、1m 90日）より前から始まる期間は、残っている粒度まで上げる。
    実際に使った粒度は応答の resolution に入る。
    """
    start, end = period.start, period.end
    used = (
        choose_resolution(start, end, container.clock.now()) if resolution == "auto" else resolution
    )
    repository = container.repository
    points: list[RawPointOut] | list[BucketPointOut]
    if used == "raw":
        points = [
            RawPointOut(
                ts=format_ts(p.ts), value=p.value, quality=p.quality, orig_ts=_ts(p.orig_ts)
            )
            for p in await repository.raw_points(device, channel, start, end)
        ]
    else:
        points = [
            BucketPointOut(
                ts=format_ts(p.ts),
                mean=p.mean,
                min=p.min,
                max=p.max,
                count=p.count,
                fault_count=p.fault_count,
            )
            for p in await repository.bucket_points(device, channel, start, end, used)
        ]
    return ReadingsOut(
        device=device,
        channel=channel,
        from_=format_ts(start),
        to=format_ts(end),
        resolution=used,
        points=points,
    )


@router.get("/stats")
async def stats(
    container: ContainerDep, device: Name, channel: Name, period: Annotated[Period, Depends()]
) -> StatsOut:
    """期間の統計（fault を除く）、しきい値超過時間、直前の期間との比較。

    粒度は /readings の auto と同じ規則。しきい値超過時間は1分平均（90日を超える期間は1時間平均）で
    数える。
    """
    found = await analyze(
        container.repository,
        container.thresholds,
        device,
        channel,
        period.start,
        period.end,
        container.clock.now(),
    )
    summary, threshold, exceeded = found.summary, found.threshold, found.exceeded
    return StatsOut(
        device=device,
        channel=channel,
        from_=format_ts(found.start),
        to=format_ts(found.end),
        resolution=found.resolution,
        mean=summary.mean,
        min=summary.min,
        max=summary.max,
        stddev=summary.stddev,
        count=summary.count,
        fault_count=summary.fault_count,
        exceeded=None
        if threshold is None or exceeded is None
        else ExceededOut(
            high=threshold.high,
            low=threshold.low,
            high_min=exceeded.high_min,
            low_min=exceeded.low_min,
            resolution=found.exceed_resolution,
        ),
        previous=PreviousOut(
            from_=format_ts(found.previous_start),
            to=format_ts(found.start),
            mean=found.previous.mean,
            diff=None if found.comparison is None else found.comparison.diff,
            rate=None if found.comparison is None else found.comparison.rate,
        ),
    )


async def _in_threads(chunks: Iterator[str]) -> AsyncIterator[str]:
    """同期の読み出しを別のスレッドで1つずつ進める。"""
    while (chunk := await asyncio.to_thread(next, chunks, None)) is not None:
        yield chunk


@router.get(
    "/readings/export",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}, "description": "CSV（UTF-8、BOM 付き）"}},
)
async def export_readings(
    container: ContainerDep,
    device: Name,
    channel: Name,
    period: Annotated[Period, Depends()],
    resolution: Annotated[Literal["raw", "1m", "1h", "auto"], Query()] = "auto",
) -> StreamingResponse:
    """時系列の CSV。ts は日本時間（APP04_TIMEZONE）。粒度は /readings と同じ規則。

    列は raw なら ts・device_id・channel・value・quality、集約なら ts（区間の始まり）・device_id・
    channel・mean・min・max・count・fault_count。
    """
    start, end = period.start, period.end
    used = (
        choose_resolution(start, end, container.clock.now()) if resolution == "auto" else resolution
    )
    days = [f"{t.astimezone(container.settings.tzinfo):%Y%m%dT%H%M}" for t in (start, end)]
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", "_".join([device, channel, used, *days]))
    return StreamingResponse(
        _in_threads(container.analytics.csv(device, channel, start, end, used)),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}.csv"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/reports")
async def reports(
    container: ContainerDep,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_LIMIT_MAX)] = PAGE_LIMIT_MAX,
) -> ReportsOut:
    """作ったレポートの一覧（期間の終わりの新しい順）。本体は /reports/{id}。"""
    found = await container.repository.reports(
        before=None if cursor is None else decode_cursor(cursor, int), limit=limit + 1
    )
    page = found[:limit]
    return ReportsOut(
        items=[
            ReportOut(
                id=r.id,
                kind=r.kind,
                period_start=format_ts(r.period_start),
                period_end=format_ts(r.period_end),
                created_at=format_ts(r.created_at),
            )
            for r in page
        ],
        next_cursor=encode_cursor(page[-1].period_end, page[-1].id) if len(found) > limit else None,
    )


@router.get("/reports/{report_id}", response_class=HTMLResponse)
async def report(container: ContainerDep, report_id: RowId) -> HTMLResponse:
    """レポートの本体（HTML）。図は /static の plotly.min.js で描く。"""
    return await report_response(container, report_id)


@router.get("/notifications")
async def notifications(
    container: ContainerDep,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_LIMIT_MAX)] = PAGE_LIMIT_MAX,
) -> NotificationsOut:
    """通知の履歴（新しい順、送り先ごとに1件。OQ-24）。続きは next_cursor を cursor に渡す。"""
    found = await container.repository.notifications(
        before=None if cursor is None else decode_cursor(cursor, int), limit=limit + 1
    )
    page = found[:limit]
    items = [
        NotificationOut(
            id=n.id or 0,  # DB から読んだものには必ずある
            channel=n.channel,
            dedupe_key=n.dedupe_key,
            kind=n.kind,
            title=n.title,
            body=n.body,
            status=n.status,
            attempts=n.attempts,
            created_at=format_ts(n.created_at),
            sent_at=_ts(n.sent_at),
        )
        for n in page
    ]
    return NotificationsOut(
        items=items,
        next_cursor=encode_cursor(page[-1].created_at, items[-1].id)
        if len(found) > limit
        else None,
    )


@router.get("/events")
async def events(
    container: ContainerDep,
    device: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    severity: Annotated[Literal["info", "warning", "critical"] | None, Query()] = None,
    from_: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    to: Annotated[AwareDatetime | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_LIMIT_MAX)] = PAGE_LIMIT_MAX,
) -> EventsOut:
    """イベントの履歴（新しい順）。続きは next_cursor を cursor に渡す。"""
    _check_order(from_, to)
    found = await container.repository.events(
        device_id=device,
        severity=severity,
        start=from_,
        end=to,
        before=None if cursor is None else decode_cursor(cursor, str),
        limit=limit + 1,
    )
    page = found[:limit]
    return EventsOut(
        items=[
            EventOut(
                msg_id=e.msg_id,
                device_id=e.device_id,
                boot_id=e.boot_id,
                seq=e.seq,
                code=e.code,
                severity=e.severity,
                message=e.message,
                channel=e.channel,
                value=e.value,
                detail=e.detail,
                ts=format_ts(e.ts),
                orig_ts=_ts(e.orig_ts),
                received_at=format_ts(e.received_at),
            )
            for e in page
        ],
        next_cursor=encode_cursor(page[-1].ts, page[-1].msg_id) if len(found) > limit else None,
    )
