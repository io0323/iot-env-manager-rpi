"""MQTT 結合テストの部品：観測役（observer）、相手役（mcu-cpp-01）、届き終わりの確認。"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import aiomqtt
from iotspec.clock import SystemClock, format_ts
from iotspec.envelope import EnvelopeBuilder
from iotspec.sim.mqtt import BrokerAddress, client_for

from envmgr.adapters.mqtt.link import MqttLink
from envmgr.lifecycle import Container
from tests.helpers import reading, wait_until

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
