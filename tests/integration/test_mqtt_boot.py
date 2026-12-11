"""MQTT 結合（`-m mqtt`、Docker の Mosquitto）：起動時の state(online) → BOOT、再接続、取り込み。

ブローカーは IOTSPEC_MQTT_URL（既定 mqtt://localhost:1883）、パスワードは IOTSPEC_MQTT_PASSWORD
（既定 iotspec-dev）。`make test-mqtt` が Mosquitto を起こしてから実行する。
観測は observer の名義で購読して行う。待ちはすべて wait_until（上限付きの条件待ち）。
テストごとに別の site を使い、ほかのテストや以前の実行の電文（retain）と混ざらないようにする。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import signal
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiomqtt
import pytest
from iotspec.clock import SystemClock, format_ts
from iotspec.envelope import EnvelopeBuilder
from iotspec.sim.mqtt import BrokerAddress, client_for

from envmgr.adapters.mqtt.link import MqttLink
from envmgr.config import Settings, load_settings
from envmgr.lifecycle import Container, build_container
from envmgr.web.routers.health import health_payload
from tests.helpers import reading, state_payload, wait_until

pytestmark = pytest.mark.mqtt

REPO_ROOT = Path(__file__).resolve().parents[2]
BROKER_URL = os.environ.get("IOTSPEC_MQTT_URL", "mqtt://localhost:1883")
PASSWORD = os.environ.get("IOTSPEC_MQTT_PASSWORD", "iotspec-dev")
CPP = "mcu-cpp-01"


@dataclass
class Seen:
    topic: str
    message: dict[str, Any]
    retain: bool

    @property
    def device_id(self) -> str:
        return str(self.message.get("device_id"))

    @property
    def kind(self) -> str:
        return self.topic.split("/", 4)[4]

    @property
    def payload(self) -> dict[str, Any]:
        value = self.message.get("payload", {})
        return value if isinstance(value, dict) else {}


class Observer:
    """observer の名義で iot/v1/{site}/# を購読し、届いた電文を順に記録する。切れたらつなぎ直す。"""

    def __init__(self, broker: BrokerAddress, site: str) -> None:
        self.broker = broker
        self.site = site
        self.seen: list[Seen] = []
        self.connections = 0
        self._task: asyncio.Task[None] | None = None

    async def _run(self) -> None:
        while True:
            try:
                async with client_for(self.broker, "observer", unique=True) as client:
                    await client.subscribe(f"iot/v1/{self.site}/#", qos=1)
                    self.connections += 1
                    async for message in client.messages:
                        payload = message.payload
                        if isinstance(payload, bytes | bytearray):
                            self.seen.append(
                                Seen(str(message.topic), json.loads(payload), message.retain)
                            )
            except aiomqtt.MqttError:
                await asyncio.sleep(0.1)  # ブローカーの再起動中。つながるまで試し続ける

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())
        await wait_until(lambda: self.connections >= 1)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def from_app(self) -> list[Seen]:
        return [s for s in self.seen if s.device_id == "app-01"]

    def boots(self) -> list[Seen]:
        return [s for s in self.from_app() if s.kind == "event" and s.payload.get("code") == "BOOT"]

    def states(self, status: str) -> list[Seen]:
        return [
            s for s in self.from_app() if s.kind == "state" and s.payload.get("status") == status
        ]


@pytest.fixture
def broker() -> BrokerAddress:
    address = BrokerAddress.parse(BROKER_URL)
    return BrokerAddress(address.host, address.port, password=PASSWORD)


@pytest.fixture
def site() -> str:
    return f"t{secrets.token_hex(4)}"


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, site: str) -> Settings:
    monkeypatch.setenv("APP04_MQTT_URL", BROKER_URL)
    monkeypatch.setenv("APP04_MQTT_PASSWORD", PASSWORD)
    monkeypatch.setenv("APP04_SITE", site)
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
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


def link_of(container: Container) -> MqttLink:
    assert isinstance(container.link, MqttLink)
    return container.link


class DevicePublisher:
    """mcu-cpp-01 の名義で電文を出す（相手役）。"""

    def __init__(self, broker: BrokerAddress, site: str) -> None:
        self.broker = broker
        self.site = site
        self.builder = EnvelopeBuilder(CPP, SystemClock())

    async def send(self, kind: str, payload: dict[str, Any], *, ts: datetime | None = None) -> None:
        message = self.builder.build(kind, payload).to_dict()
        if ts is not None:
            message["ts"] = format_ts(ts)
        async with client_for(self.broker, CPP, unique=True) as client:
            await client.publish(
                f"iot/v1/{self.site}/{CPP}/{kind}",
                json.dumps(message),
                qos=1,
                retain=kind == "state",
            )


async def sync_point(publisher: DevicePublisher, observer: Observer, app: Container) -> None:
    """ここまでに app-01 が出した電文が observer に届き終わったことを確かめる。

    app-01 は購読の前に BOOT を出すので、app-01 が受け取った目印の電文が observer に届いていれば、
    それより前に app-01 が出した電文はすべて observer に届いている（ブローカーは順に配る）。
    """
    marker = 1000.0 + secrets.randbelow(1000)
    await publisher.send("telemetry", {"readings": [reading("temp_air", marker)]})

    def arrived() -> bool:
        record = app.registry.get(CPP)
        got = record is not None and "temp_air" in record.latest
        got = got and record is not None and record.latest["temp_air"].value == marker
        return got and any(
            s.device_id == CPP and s.payload.get("readings", [{}])[0].get("value") == marker
            for s in observer.seen
        )

    await wait_until(arrived)


async def test_boot_once_after_online(app: Container, observer: Observer) -> None:
    await wait_until(lambda: len(observer.boots()) >= 1)
    own = observer.from_app()
    online = observer.states("online")
    assert online, "state(online) が出ていない"
    first_online = own.index(online[0])
    boot = observer.boots()[0]
    assert first_online < own.index(boot), "BOOT が state(online) より先に来た"
    assert online[0].retain or online[0].message["payload"]["status"] == "online"
    assert boot.payload["detail"] == {
        "reset_reason": "power_on",
        "platform_reason": "no_previous_record",
    }
    assert boot.message["boot_id"] == app.boot_id == online[0].message["boot_id"]
    assert (online[0].message["seq"], boot.message["seq"]) == (0, 0)

    health = health_payload(app)
    assert health["mqtt"]["connected"] is True
    assert len(observer.boots()) == 1


async def test_reconnect_after_broker_restart_does_not_repeat_boot(
    app: Container, observer: Observer, broker: BrokerAddress, site: str
) -> None:
    link = link_of(app)
    await wait_until(lambda: len(observer.boots()) == 1 and link.connect_count == 1)

    restart = await asyncio.create_subprocess_exec(
        "docker", "compose", "restart", "mosquitto", cwd=REPO_ROOT
    )
    assert await restart.wait() == 0

    await wait_until(lambda: link.connect_count >= 2 and link.connected, timeout=60)
    await wait_until(lambda: len(observer.states("online")) >= 2, timeout=30)
    await sync_point(DevicePublisher(broker, site), observer, app)

    assert len(observer.boots()) == 1, "再接続で BOOT を出し直した"
    # 再接続の state(online) は同じ boot_id で、seq は進む
    first, second = observer.states("online")[0], observer.states("online")[-1]
    assert second.message["boot_id"] == first.message["boot_id"]
    assert second.message["seq"] > first.message["seq"]


async def test_ingest_and_clock_skew_without_clock_skew_event(
    app: Container, observer: Observer, broker: BrokerAddress, site: str
) -> None:
    """時刻ずれの telemetry を受けても CLOCK_SKEW を発行せず、件数（/health）にだけ残す（#65）。"""
    await wait_until(lambda: len(observer.boots()) == 1 and link_of(app).connected)
    publisher = DevicePublisher(broker, site)
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}]
    await publisher.send("state", state_payload("online", channels=channels))
    skewed = datetime.now(UTC) - timedelta(minutes=10)
    for value in (21.5, 21.6):
        await publisher.send("telemetry", {"readings": [reading("temp_air", value)]}, ts=skewed)

    await wait_until(lambda: app.ingestor.counts["clock_skew"] == 2)
    await sync_point(publisher, observer, app)

    assert app.registry.status(CPP) == "online"
    events = [s for s in observer.from_app() if s.kind == "event"]
    assert [e.payload["code"] for e in events] == ["BOOT"]
    health = health_payload(app)
    assert health["counts"]["clock_skew"] == 2
    assert health["mqtt"]["last_received_at"] is not None


@pytest.fixture
def scenario_env(site: str) -> Iterator[dict[str, str]]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("APP04_")}
    env.update({"APP04_MQTT_URL": BROKER_URL, "APP04_MQTT_PASSWORD": PASSWORD, "APP04_SITE": site})
    yield env


async def test_contract_scenario_stops_cleanly_on_sigterm(
    observer: Observer, scenario_env: dict[str, str]
) -> None:
    """`app04 --contract-scenario` は SIGTERM で state(offline) を出し、終了コード 0 で終わる。"""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "envmgr.cli",
        "--contract-scenario",
        env=scenario_env,
        stderr=subprocess.PIPE,
    )
    try:
        await wait_until(lambda: len(observer.boots()) == 1, timeout=30)
        process.send_signal(signal.SIGTERM)
        _, stderr = await asyncio.wait_for(process.communicate(), 30)
    finally:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    assert process.returncode == 0, stderr.decode()
    assert "停止しました" in stderr.decode()
    await wait_until(lambda: len(observer.states("offline")) >= 1)
    offline = observer.states("offline")[-1]
    online = observer.states("online")[-1]
    # 正常停止の offline は seq を進めない（次に使う seq）
    assert offline.message["seq"] == online.message["seq"] + 1
