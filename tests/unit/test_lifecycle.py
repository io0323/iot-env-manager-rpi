"""起動と停止の順序（詳細設計 第3章）：ロック → 起動要因 → … → offline → 印 → ロックを外す。"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Iterator
from pathlib import Path

import pytest
from iotspec.profile import PROFILE_DIR, load_profile
from iotspec.schema import validate

from envmgr.adapters.mqtt.link import MqttLink, NotConnectedError
from envmgr.adapters.system.process_lock import LockHeldError
from envmgr.config import Settings, load_settings
from envmgr.contract_scenario import IMPLEMENTED_PHASE, STEPS, run_contract_scenario
from envmgr.domain.boot import BootDecision
from envmgr.lifecycle import build_container, package_version, state_payload_factory


@pytest.fixture
def closed_port() -> Iterator[int]:
    """誰も待ち受けていないポート（接続は即座に拒否される）。"""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    yield port


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, closed_port: int) -> Settings:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_MQTT_URL", f"mqtt://127.0.0.1:{closed_port}")
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    return load_settings()


async def test_start_and_stop_write_marker_and_release_lock(settings: Settings) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")
    assert container.boot == BootDecision("power_on", "no_previous_record")
    assert container.lock is not None and container.lock.held
    with pytest.raises(LockHeldError):
        build_container(settings, os_boot_id=lambda: "os-1")

    await container.start()
    assert isinstance(container.link, MqttLink)
    assert not container.link.connected  # ブローカーがない：再接続を待つ
    with pytest.raises(NotConnectedError):
        await container.link.publish("event", {"code": "BOOT", "severity": "info"})
    await container.stop()
    await container.stop()  # 2回目は何もしない
    assert not container.lock.held
    assert (settings.state_dir / "clean-shutdown").read_text() == "clean\n"

    # 正常停止のあと同じ OS で起動 → software。その次に異常終了の形（印なし）→ watchdog
    again = build_container(settings, os_boot_id=lambda: "os-1")
    assert again.boot == BootDecision("software", "clean_shutdown_marker")
    assert again.lock is not None
    again.lock.release()
    third = build_container(settings, os_boot_id=lambda: "os-1")
    assert third.boot == BootDecision("watchdog", "same_os_boot")
    assert third.lock is not None
    third.lock.release()


def test_lock_is_released_when_building_fails(settings: Settings, tmp_path: Path) -> None:
    broken = settings.model_copy(update={"profiles_dir": tmp_path})  # app-01.yaml がない
    with pytest.raises(FileNotFoundError):
        build_container(broken, os_boot_id=lambda: "os-1")
    container = build_container(settings, os_boot_id=lambda: "os-1")
    assert container.lock is not None
    container.lock.release()


def test_state_payload_from_profile_is_schema_valid(settings: Settings) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")
    assert container.lock is not None
    container.lock.release()
    assert isinstance(container.link, MqttLink)
    link = container.link
    make = state_payload_factory(load_profile(PROFILE_DIR / "app-01.yaml"), package_version())
    online = make("online")
    assert online == {
        "status": "online",
        "mode": "normal",
        "channels": [],
        "actuators": [],
        "fw_version": package_version(),
    }
    envelope = link.builder.build("state", online)
    assert validate(envelope.to_dict()) == []
    # LWT（offline）は seq を進めず、次に使う seq を入れる
    will = link._will()
    assert will.retain and will.qos == 1
    assert will.topic == "iot/v1/home/app-01/state"
    assert isinstance(will.payload, str)
    lwt = json.loads(will.payload)
    assert validate(lwt) == []
    assert lwt["payload"]["status"] == "offline"
    assert lwt["seq"] == envelope.seq + 1
    assert link.builder.counter.peek("state") == lwt["seq"]
    assert link.subscriptions() == [
        "iot/v1/home/+/telemetry",
        "iot/v1/home/+/event",
        "iot/v1/home/+/state",
        "iot/v1/home/app-01/request/ack",
    ]


async def test_contract_scenario_runs_until_stopped(settings: Settings) -> None:
    container = build_container(settings, os_boot_id=lambda: "os-1")
    stop = asyncio.Event()
    task = asyncio.create_task(run_contract_scenario(container, stop))
    await asyncio.sleep(0)
    assert not task.done()
    stop.set()
    await asyncio.wait_for(task, 10)
    assert container.lock is not None and not container.lock.held
    assert (settings.state_dir / "clean-shutdown").exists()


def test_contract_scenario_table() -> None:
    """第11章の表の骨組み。P1 で動かすのは 0秒の行（state(online) → BOOT）だけ。"""
    assert [s.at_s for s in STEPS] == [0, 1, 2, 3, 4]
    assert [s for s in STEPS if s.phase <= IMPLEMENTED_PHASE] == [STEPS[0]]
    assert STEPS[0].checks == ("boot_after_online",)
