"""テストの共通部品：電文の組み立て、条件待ち、偽物の MqttLink。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from iotspec.clock import Clock, VirtualClock, format_ts
from iotspec.envelope import Envelope, EnvelopeBuilder, SeqCounter

from envmgr.adapters.mqtt.link import NotConnectedError
from envmgr.domain.notify_rules import Channel

T0 = datetime(2026, 12, 12, 3, 0, 0, tzinfo=UTC)
"""テストの基準時刻（UTC）。"""
SITE = "home"
SESSION_SECRET = "test-session-secret-0123456789abcdef"


def virtual_clock(start: datetime = T0) -> VirtualClock:
    return VirtualClock(start)


def builder(device_id: str, clock: Clock, boot_id: str = "0000000a") -> EnvelopeBuilder:
    return EnvelopeBuilder(device_id, clock, SeqCounter(boot_id))


def topic(device_id: str, kind: str, site: str = SITE) -> str:
    return f"iot/v1/{site}/{device_id}/{kind}"


def encode(message: Mapping[str, Any]) -> bytes:
    return json.dumps(message).encode()


def build(
    b: EnvelopeBuilder,
    kind: str,
    payload: Mapping[str, Any],
    *,
    ts: datetime | None = None,
    ts_source: str = "device",
    seq: int | None = None,
) -> dict[str, Any]:
    """エンベロープを組み立てて dict で返す（seq・ts は上書きできる）。"""
    message = b.build(kind, payload).to_dict()
    if ts is not None:
        message["ts"] = format_ts(ts)
    if seq is not None:
        message["seq"] = seq
    message["ts_source"] = ts_source
    return message


def reading(
    channel: str, value: float, unit: str = "degC", quality: str = "good"
) -> dict[str, Any]:
    return {"channel": channel, "value": value, "unit": unit, "quality": quality}


def state_payload(
    status: str = "online",
    *,
    channels: list[dict[str, Any]] | None = None,
    actuators: list[dict[str, Any]] | None = None,
    bridged_by: str | None = None,
    mode: str = "auto",
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": status,
        "mode": mode,
        "channels": channels if channels is not None else [],
        "actuators": actuators if actuators is not None else [],
        "fw_version": "test",
    }
    if bridged_by is not None:
        payload["bridged_by"] = bridged_by
    return payload


async def wait_until(
    predicate: Callable[[], bool],
    timeout: float = 10.0,  # noqa: ASYNC109 - 詳細設計 第11章の wait_until(pred, timeout)
    interval: float = 0.02,
) -> None:
    """predicate が真になるまで待つ（上限 timeout 秒）。間に合わなければ AssertionError。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"{timeout} 秒待っても条件が成り立たない")
        await asyncio.sleep(interval)


async def wait_until_async(
    predicate: Callable[[], Awaitable[bool]],
    timeout: float = 10.0,  # noqa: ASYNC109 - wait_until と同じ
    interval: float = 0.05,
) -> None:
    """await の要る条件（API の応答など）の wait_until。"""
    deadline = time.monotonic() + timeout
    while not await predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"{timeout} 秒待っても条件が成り立たない")
        await asyncio.sleep(interval)


@dataclass
class FakeLink:
    """MqttLink の偽物（LinkStatus・EventLink・RequestLink を満たす）。

    発行したものは published に残す。clock を渡すと、エンベロープの時刻にその時計を使う。
    """

    connected: bool = True
    last_received_at: datetime | None = None
    boot_id: str = "1234abcd"
    boot_sent: bool = True
    published: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    clock: Clock = field(default_factory=lambda: VirtualClock(T0))
    _builder: EnvelopeBuilder | None = None

    @property
    def ready(self) -> bool:
        return self.connected

    async def publish(self, kind: str, payload: Mapping[str, Any]) -> Envelope:
        if not self.connected:
            raise NotConnectedError("MQTT につながっていない")
        self.published.append((kind, dict(payload)))
        if self._builder is None:
            self._builder = builder("app-01", self.clock, self.boot_id)
        return self._builder.build(kind, payload)

    def requests(self) -> list[dict[str, Any]]:
        """発行した request の payload。"""
        return [p for kind, p in self.published if kind == "request"]


@dataclass
class FakeSender:
    """通知の送り先の偽物。failures に入れた例外を、送信のたびに1つずつ送出する。"""

    channel: Channel = "discord"
    sent: list[tuple[str, str]] = field(default_factory=list)
    failures: list[Exception] = field(default_factory=list)

    async def send(self, title: str, body: str) -> None:
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append((title, body))

    @property
    def titles(self) -> list[str]:
        return [title for title, _ in self.sent]
