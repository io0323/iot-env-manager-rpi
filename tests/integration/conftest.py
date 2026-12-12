"""MQTT 結合テストの fixture。テストごとに別の site と一時 DB を使う。"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from iotspec.sim.mqtt import BrokerAddress

from envmgr.config import Settings, load_settings
from envmgr.lifecycle import Container, build_container
from tests.helpers import SESSION_SECRET
from tests.integration.support import BROKER_URL, PASSWORD, Observer


@pytest.fixture
def broker() -> BrokerAddress:
    address = BrokerAddress.parse(BROKER_URL)
    return BrokerAddress(address.host, address.port, password=PASSWORD)


@pytest.fixture
def site() -> str:
    return f"t{secrets.token_hex(4)}"


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, site: str, db_path: Path) -> Settings:
    monkeypatch.setenv("APP04_DB_PATH", str(db_path))
    monkeypatch.setenv("APP04_MQTT_URL", BROKER_URL)
    monkeypatch.setenv("APP04_MQTT_PASSWORD", PASSWORD)
    monkeypatch.setenv("APP04_SITE", site)
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("APP04_SESSION_SECRET", SESSION_SECRET)
    return load_settings()


@pytest.fixture
async def observer(broker: BrokerAddress, site: str) -> AsyncIterator[Observer]:
    obs = Observer(broker, site)
    await obs.start()
    yield obs
    await obs.stop()


@pytest.fixture
async def app(settings: Settings, observer: Observer) -> AsyncIterator[Container]:
    container = build_container(settings, os_boot_id=lambda: "os-boot-1")
    await container.start()
    try:
        yield container
    finally:
        await container.stop()
