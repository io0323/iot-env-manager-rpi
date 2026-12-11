"""FastAPI のアプリ（詳細設計 第2章・第8章）。lifespan で常駐の部品を起動・停止する。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from envmgr.config import Settings
from envmgr.lifecycle import Container
from envmgr.web.routers import health

__all__ = ["create_app"]


def create_app(settings: Settings, container: Container) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        await container.start()
        try:
            yield
        finally:
            await container.stop()

    app = FastAPI(title="app04", version=container.version, lifespan=lifespan)
    app.state.settings = settings
    app.state.container = container
    app.include_router(health.router)
    return app
