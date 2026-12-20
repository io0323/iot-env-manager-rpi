"""画面（詳細設計 第8章）：ログイン、ダッシュボード、グラフ、操作、イベント。

部分の更新は partials.py。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from envmgr.constants import (
    API_PREFIX,
    HOLD_MAX_HOURS,
    HOLD_PRESETS_MIN,
    NOTIFICATIONS_SHOWN,
    PAGE_LIMIT_MAX,
    RETENTION_EVENTS_DAYS,
    USER_NAME_MAX,
)
from envmgr.domain.outages import UPSTREAM_LOST, UPSTREAM_RESTORED
from envmgr.lifecycle import Container
from envmgr.services.accounts import LoginLockedError
from envmgr.services.records import DroppedTotal
from envmgr.web.auth import PageUser, container_of, require_page_role, session_codec_of
from envmgr.web.charts import MAX_SERIES, RANGES, available_series
from envmgr.web.cursor import decode_cursor, encode_cursor
from envmgr.web.routers.partials import control_context, dashboard_context, output_views
from envmgr.web.views import render

__all__ = ["router"]

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)

ContainerDep = Annotated[Container, Depends(container_of)]
ViewerPage = Annotated[PageUser, Depends(require_page_role("viewer"))]

EVENT_RANGES: dict[str, tuple[str, int]] = {
    "1d": ("24時間", 1),
    "7d": ("7日", 7),
    "30d": ("30日", 30),
    "365d": ("1年", RETENTION_EVENTS_DAYS),
}


def _safe_next(value: str | None) -> str:
    """ログインのあとの行き先。このサイトの中のパスだけを許す。"""
    if value is None or not value.startswith("/") or value.startswith("//"):
        return "/"
    return "/" if any(c == "\\" or ord(c) < 0x20 for c in value) else value


@router.get("/login")
async def login_page(
    request: Request, next_: Annotated[str | None, Query(alias="next")] = None
) -> Response:
    return render(request, "login.html", next=_safe_next(next_), user_name="", error=None)


@router.post("/login")
async def login(
    request: Request,
    container: ContainerDep,
    name: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next_: Annotated[str | None, Form(alias="next")] = None,
) -> Response:
    target = _safe_next(next_)
    status, error, headers = 401, "ユーザー名かパスワードが違います", dict[str, str]()
    if len(name) <= USER_NAME_MAX:
        try:
            identity = await container.accounts.login(name, password)
        except LoginLockedError as exc:
            minutes = math.ceil(exc.remaining.total_seconds() / 60)
            status = 429
            error = f"失敗が続いたため、ログインを止めています（あと約{minutes}分）"
            headers["Retry-After"] = str(math.ceil(exc.remaining.total_seconds()))
        else:
            if identity is not None:
                response = RedirectResponse(target, 303)
                session_codec_of(request).issue(response, identity.name)
                return response
    return render(
        request,
        "login.html",
        status_code=status,
        headers=headers,
        next=target,
        user_name=name,
        error=error,
    )


@router.post("/logout")
async def logout(request: Request, _: ViewerPage) -> Response:
    """htmx から呼ぶ（CSRF の検査はほかの変更系と同じ）。"""
    response = Response(status_code=204, headers={"HX-Redirect": "/login"})
    session_codec_of(request).clear(response)
    return response


@router.get("/")
async def dashboard(request: Request, container: ContainerDep, user: ViewerPage) -> Response:
    return render(
        request, "dashboard.html", user=user, page="dashboard", **await dashboard_context(container)
    )


@router.get("/charts")
async def charts(request: Request, container: ContainerDep, user: ViewerPage) -> Response:
    return render(
        request,
        "charts.html",
        user=user,
        page="charts",
        series=await available_series(container),
        ranges=RANGES,
        max_series=MAX_SERIES,
    )


@router.get("/control")
async def control(request: Request, container: ContainerDep, user: ViewerPage) -> Response:
    return render(
        request,
        "control.html",
        user=user,
        page="control",
        outputs=output_views(container, user),
        presets=HOLD_PRESETS_MIN,
        max_hours=HOLD_MAX_HOURS,
        **await control_context(container, user),
    )


@router.get("/api/docs")
async def api_docs(request: Request, user: ViewerPage) -> Response:
    """OpenAPI の画面。Swagger UI を同梱のファイルから出す（既定の /docs は CDN を読む）。"""
    return render(
        request, "api_docs.html", user=user, page="api", openapi=f"{API_PREFIX}/openapi.json"
    )


@router.get("/events")
async def events(
    request: Request,
    container: ContainerDep,
    user: ViewerPage,
    range_: Annotated[Literal["1d", "7d", "30d", "365d"], Query(alias="range")] = "7d",
    device: Annotated[str, Query(max_length=64)] = "",
    severity: Annotated[Literal["", "info", "warning", "critical"], Query()] = "",
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    """イベントの履歴。UPSTREAM_LOST〜RESTORED は1回の断にまとめ、下の一覧には出さない。"""
    now = container.clock.now()
    start = now - timedelta(days=EVENT_RANGES[range_][1])
    end = now + timedelta(days=1)  # 機器の時計が少し進んでいても落とさない
    found = await container.repository.events(
        device_id=device or None,
        severity=severity or None,
        start=start,
        before=None if cursor is None else decode_cursor(cursor, str),
        exclude_codes=(UPSTREAM_LOST, UPSTREAM_RESTORED),
        limit=PAGE_LIMIT_MAX + 1,
    )
    outages: list[Any] = []
    dropped: list[DroppedTotal] = []
    if cursor is None and severity in ("", "warning"):
        # 期間の前に始まった断も、期間に掛かっていれば出す
        since: datetime = now - timedelta(days=RETENTION_EVENTS_DAYS)
        outages = [
            o
            for o in await container.repository.upstream_outages(since, end, device or None)
            if o.restored_at is None or o.restored_at >= start
        ][::-1]
        dropped = await container.repository.dropped_totals(start, end, device or None)
    page = found[:PAGE_LIMIT_MAX]
    return render(
        request,
        "events.html",
        user=user,
        page="events",
        events=page,
        outages=outages,
        dropped=dropped,
        ranges=EVENT_RANGES,
        selected={"range": range_, "device": device, "severity": severity},
        devices=[d.device_id for d in await container.repository.devices()],
        notifications=await container.repository.notifications(limit=NOTIFICATIONS_SHOWN)
        if cursor is None
        else None,
        next_cursor=encode_cursor(page[-1].ts, page[-1].msg_id)
        if len(found) > PAGE_LIMIT_MAX
        else None,
    )


@router.get("/events/notifications")
async def notifications(
    request: Request,
    container: ContainerDep,
    user: ViewerPage,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    """通知の記録。送り先が1つもなくても残る（D4）。"""
    found = await container.repository.notifications(
        before=None if cursor is None else decode_cursor(cursor, int), limit=PAGE_LIMIT_MAX + 1
    )
    page = found[:PAGE_LIMIT_MAX]
    last = page[-1].id if len(found) > PAGE_LIMIT_MAX else None
    return render(
        request,
        "notifications.html",
        user=user,
        page="events",
        notifications=page,
        next_cursor=None if last is None else encode_cursor(page[-1].created_at, last),
    )
