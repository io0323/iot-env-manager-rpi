"""レポートの画面（/reports、詳細設計 第9章「レポート」、FR-10・11）。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, Response

from envmgr.constants import PAGE_LIMIT_MAX, REPORT_AT_HOUR
from envmgr.web.cursor import RowId, decode_cursor, encode_cursor
from envmgr.web.reports import report_response
from envmgr.web.routers.partials import ContainerDep, ViewerPage
from envmgr.web.views import render

__all__ = ["router"]

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)


@router.get("/reports")
async def reports(
    request: Request,
    container: ContainerDep,
    user: ViewerPage,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    found = await container.repository.reports(
        before=None if cursor is None else decode_cursor(cursor, int), limit=PAGE_LIMIT_MAX + 1
    )
    page = found[:PAGE_LIMIT_MAX]
    zone = container.settings.tzinfo
    return render(
        request,
        "reports.html",
        user=user,
        page="reports",
        reports=[(r, r.period_start.astimezone(zone).date()) for r in page],
        at_hour=REPORT_AT_HOUR,
        next_cursor=encode_cursor(page[-1].period_end, page[-1].id)
        if len(found) > PAGE_LIMIT_MAX
        else None,
    )


@router.get("/reports/{report_id}")
async def report(container: ContainerDep, _: ViewerPage, report_id: RowId) -> Response:
    """保存した HTML をそのまま返す。"""
    return await report_response(container, report_id)
