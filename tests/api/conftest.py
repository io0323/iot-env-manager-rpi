"""API テストの部品：一時 DB、偽物の MqttLink（FakeLink）、トークン付きの httpx クライアント。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from iotspec.clock import VirtualClock
from iotspec.profile import PROFILE_DIR
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore, insert_token
from envmgr.adapters.profiles import ProfileStore
from envmgr.config import Settings, load_settings
from envmgr.domain.access import ROLES, hash_token
from envmgr.domain.boot import BootDecision
from envmgr.lifecycle import Container
from envmgr.services.ingestor import Ingestor
from envmgr.services.maintenance import Maintenance
from envmgr.services.registry import DeviceRegistry
from envmgr.services.writer import DbWriter
from envmgr.web.app import create_app
from tests.helpers import T0, FakeLink, virtual_clock


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db_path: Path) -> Settings:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP04_DB_PATH", str(db_path))
    return load_settings()


@pytest.fixture
def clock() -> VirtualClock:
    return virtual_clock()


@pytest.fixture
def link() -> FakeLink:
    return FakeLink()


@pytest.fixture
def container(
    settings: Settings,
    clock: VirtualClock,
    link: FakeLink,
    store: SqliteStore,
    repository: SqliteRepository,
) -> Container:
    registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
    writer = DbWriter(store, clock)
    return Container(
        settings=settings,
        clock=clock,
        version="0.0.0.test",
        boot=BootDecision("watchdog", "same_os_boot"),
        boot_id=link.boot_id,
        registry=registry,
        ingestor=Ingestor(settings.site, registry, records=writer),
        link=link,
        repository=repository,
        writer=writer,
        maintenance=Maintenance(writer, registry, clock, settings.tzinfo, link),
        started_at=clock.now(),
    )


@pytest.fixture
async def anonymous(settings: Settings, container: Container) -> AsyncIterator[httpx.AsyncClient]:
    """トークンなしのクライアント。"""
    transport = httpx.ASGITransport(app=create_app(settings, container), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def bearer(role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer token-{role}"}


@pytest.fixture
async def client(anonymous: httpx.AsyncClient, write_engine: AsyncEngine) -> httpx.AsyncClient:
    """viewer のトークンを持つクライアント。DB には役割ごとのトークンがある。"""
    async with write_engine.begin() as conn:
        for role in ROLES:
            await insert_token(conn, role, role, hash_token(f"token-{role}"), T0)
    anonymous.headers.update(bearer("viewer"))
    return anonymous
