"""FastAPI のアプリ（詳細設計 第2章・第8章）。lifespan で常駐の部品を起動・停止する。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from envmgr.config import Settings
from envmgr.lifecycle import Container
from envmgr.web import problems
from envmgr.web.routers import api, health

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
    # OpenAPI は /api/v1/openapi.json（参照権限）。画面 /api/docs は P3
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
    problems.install(app)
    app.include_router(health.router)
    app.include_router(api.router)
    return app
