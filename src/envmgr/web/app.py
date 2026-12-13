"""FastAPI のアプリ（詳細設計 第2章・第8章）。lifespan で常駐の部品を起動・停止する。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from envmgr.config import Settings
from envmgr.lifecycle import Container
from envmgr.web import problems
from envmgr.web.auth import LoginRequiredError
from envmgr.web.routers import (
    analytics_pages,
    api,
    health,
    operations,
    pages,
    partials,
    report_pages,
    schedule_pages,
    schedules,
    settings_pages,
)
from envmgr.web.session import SessionCodec
from envmgr.web.views import STATIC_DIR

__all__ = ["create_app"]


def create_app(settings: Settings, container: Container) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await container.start()
        try:
            yield
        finally:
            await container.stop()

    # 既定の /docs・/redoc は CDN の資材を読み、/openapi.json は認証がないので使わない。
    # OpenAPI は /api/v1/openapi.json、画面は /api/docs（どちらも参照権限）
    app = FastAPI(
        title="app04",
        version=container.version,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.container = container
    app.state.session_codec = SessionCodec(settings, container.clock)
    problems.install(app)
    partials.install_form_errors(app)
    app.add_exception_handler(LoginRequiredError, _to_login)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    for module in (
        health,
        api,
        operations,
        schedules,
        pages,
        partials,
        schedule_pages,
        analytics_pages,
        report_pages,
        settings_pages,
    ):
        app.include_router(module.router)
    return app


async def _to_login(request: Request, _: Exception) -> Response:
    """画面はログインへ送る。htmx の部分の更新なら、ページごと移らせる（HX-Redirect）。"""
    if "HX-Request" in request.headers:
        return Response(status_code=401, headers={"HX-Redirect": "/login"})
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?{urlencode({'next': path})}", 303)
