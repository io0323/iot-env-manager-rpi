"""GET /health の形（詳細設計 第4章「件数の公開」・第8章）。MQTT は偽物（FakeLink）。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from iotspec.clock import VirtualClock
from iotspec.profile import PROFILE_DIR

from envmgr.adapters.profiles import ProfileStore
from envmgr.config import Settings, load_settings
from envmgr.domain.boot import BootDecision
from envmgr.lifecycle import Container
from envmgr.services.ingestor import COUNTER_NAMES, Ingestor
from envmgr.services.registry import DeviceRegistry
from envmgr.web.app import create_app
from tests.helpers import FakeLink, build, builder, encode, reading, topic, virtual_clock


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Settings:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path))
    return load_settings()


@pytest.fixture
def clock() -> VirtualClock:
    return virtual_clock()


@pytest.fixture
def link() -> FakeLink:
    return FakeLink()


@pytest.fixture
def container(settings: Settings, clock: VirtualClock, link: FakeLink) -> Container:
    registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
    return Container(
        settings=settings,
        clock=clock,
        version="0.1.0.dev1",
        boot=BootDecision("watchdog", "same_os_boot"),
        boot_id=link.boot_id,
        registry=registry,
        ingestor=Ingestor(settings.site, registry),
        link=link,
        started_at=clock.now(),
    )


async def get_health(settings: Settings, container: Container) -> httpx.Response:
    app = create_app(settings, container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get("/health")


async def test_health_shape(settings: Settings, container: Container) -> None:
    response = await get_health(settings, container)
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": "0.1.0.dev1",
        "boot_id": "1234abcd",
        "reset_reason": "watchdog",
        "platform_reason": "same_os_boot",
        "started_at": "2026-12-12T03:00:00.000Z",
        "db": None,
        "mqtt": {"connected": True, "last_received_at": None},
        "counts": dict.fromkeys(COUNTER_NAMES, 0),
    }


async def test_health_reflects_link_and_counts(
    settings: Settings, container: Container, clock: VirtualClock, link: FakeLink
) -> None:
    link.connected = False
    link.last_received_at = clock.now() + timedelta(seconds=5, milliseconds=250)
    skewed = clock.now() - timedelta(minutes=10)
    message = build(
        builder("mcu-cpp-01", clock),
        "telemetry",
        {"readings": [reading("temp_air", 1.0)]},
        ts=skewed,
    )
    container.ingestor.handle(topic("mcu-cpp-01", "telemetry"), encode(message), clock.now())
    container.ingestor.handle(topic("mcu-cpp-01", "telemetry"), b"{", clock.now())

    body = (await get_health(settings, container)).json()
    assert body["mqtt"] == {"connected": False, "last_received_at": "2026-12-12T03:00:05.250Z"}
    assert body["counts"]["clock_skew"] == 1
    assert body["counts"]["json_invalid"] == 1


async def test_health_needs_no_auth(settings: Settings, container: Container) -> None:
    response = await get_health(settings, container)
    assert "www-authenticate" not in response.headers
    assert response.status_code == 200
