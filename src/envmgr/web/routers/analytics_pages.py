"""分析の画面（/analytics、詳細設計 第9章「分析」、FR-05）。更新は「表示」を押したときだけ。"""

from __future__ import annotations

from typing import Annotated, Final
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response
from iotspec.clock import format_ts

from envmgr.constants import API_PREFIX, PAGE_LIMIT_MAX, RETENTION_1M_DAYS
from envmgr.services.analytics import analyze
from envmgr.web.charts import RANGES, available_series
from envmgr.web.problems import ProblemError
from envmgr.web.routers.partials import ContainerDep, RangeName, ViewerPage, chosen_period
from envmgr.web.views import render

__all__ = ["router"]

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)

COMPARISON: Final = {"24h": "前日比", "7d": "前週比"}
"""比べ方はどれも「同じ長さの直前の期間」。長さが1日・1週間のときだけ、この呼び方にする。"""
OTHER_COMPARISON: Final = "直前の期間との比較"


@router.get("/analytics")
async def analytics(
    request: Request,
    container: ContainerDep,
    user: ViewerPage,
    series: Annotated[list[str] | None, Query(max_length=PAGE_LIMIT_MAX)] = None,
    range_: Annotated[RangeName, Query(alias="range")] = "24h",
    from_: Annotated[str, Query(alias="from", max_length=40)] = "",
    to: Annotated[str, Query(max_length=40)] = "",
) -> Response:
    available = await available_series(container)
    if series is None and "range" not in request.query_params:  # 開いたとき
        chosen = available[:1]
    else:
        chosen = [s for s in available if s.id in (series or [])]
    error, rows, period = None, [], None
    try:
        period = chosen_period(container, range_, from_, to)
    except ProblemError as exc:
        error = exc.detail
    else:
        start, end = period
        for key in chosen:
            found = await analyze(
                container.repository,
                container.thresholds,
                key.device_id,
                key.channel,
                start,
                end,
                container.clock.now(),
            )
            query = {"device": key.device_id, "channel": key.channel}
            query |= {"from": format_ts(start), "to": format_ts(end)}
            csv = f"{API_PREFIX}/readings/export?{urlencode(query)}"
            rows.append({"key": key, "found": found, "csv": csv})
        if not chosen and available:
            error = "チャネルを選んでください"
    return render(
        request,
        "analytics.html",
        status_code=200 if period is not None else 422,
        user=user,
        page="analytics",
        available=available,
        chosen={s.id for s in chosen},
        ranges=RANGES,
        selected={"range": range_, "from": from_, "to": to},
        period=period,
        rows=rows,
        error=error,
        comparison=COMPARISON.get(range_, OTHER_COMPARISON),
        minute_days=RETENTION_1M_DAYS,
    )
