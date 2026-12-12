"""MqttLink：ブローカーとの接続（詳細設計 第2章・第3章）。

- ユーザー名・クライアント ID は app-01。LWT は state offline
  （retain、seq は進めず SeqCounter.peek）
- 接続のたびに state(online、retain) を発行する。
  **最初の接続のときだけ**その直後に event BOOT を1回。
  再接続では BOOT を出さない（共通仕様 第6章、#58）
- 購読：iot/v1/{site}/+/telemetry・+/event・+/state と iot/v1/{site}/app-01/request/ack（QoS 1）
- 切断されたら指数バックオフ（1→2→4…→30秒）で再接続を続ける
- 送信は kind ごとの上限（PublishThrottle）を通す。
  QoS 1 の確認待ちは32件まで（paho の max inflight）
- 停止：state(offline、retain) を発行してから DISCONNECT（LWT は出ない）
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Protocol

import aiomqtt
from iotspec.clock import Clock
from iotspec.constants import (
    KIND_EVENT,
    KIND_REQUEST_ACK,
    KIND_STATE,
    KIND_TELEMETRY,
    MQTT_MAX_IN_FLIGHT,
    QOS_BY_KIND,
    RETAIN_KINDS,
    SCHEMA_NAMES,
    TOPIC_FORMAT,
)
from iotspec.envelope import Envelope, EnvelopeBuilder
from iotspec.ids import new_ulid
from iotspec.sim.mqtt import BrokerAddress

from envmgr.adapters.mqtt.throttle import PublishThrottle
from envmgr.constants import (
    DEVICE_ID,
    MQTT_KEEPALIVE_S,
    RECONNECT_FACTOR,
    RECONNECT_INITIAL_S,
    RECONNECT_MAX_S,
    SHUTDOWN_PUBLISH_TIMEOUT_S,
    SUBSCRIBE_QOS,
)

__all__ = ["Backoff", "LinkStatus", "MessageHandler", "MqttLink", "NotConnectedError"]

logger = logging.getLogger(__name__)

MessageHandler = Callable[[str, bytes, datetime], object]
"""(topic, payload, received_at) を受け取る。戻り値は使わない。"""


class NotConnectedError(RuntimeError):
    """ブローカーにつながっていない。"""


class LinkStatus(Protocol):
    """/health が読む MqttLink の状態（API テストでは偽物に替える）。"""

    @property
    def connected(self) -> bool: ...

    @property
    def last_received_at(self) -> datetime | None: ...

    @property
    def boot_id(self) -> str: ...


class Backoff:
    """再接続の待ち時間：initial から factor 倍ずつ、maximum で頭打ち。接続できたら reset。"""

    def __init__(
        self,
        initial: float = RECONNECT_INITIAL_S,
        maximum: float = RECONNECT_MAX_S,
        factor: float = RECONNECT_FACTOR,
    ) -> None:
        self.initial = initial
        self.maximum = maximum
        self.factor = factor
        self._next = initial

    def next(self) -> float:
        delay = self._next
        self._next = min(self.maximum, self._next * self.factor)
        return delay

    def reset(self) -> None:
        self._next = self.initial


class MqttLink:
    def __init__(
        self,
        *,
        broker: BrokerAddress,
        password: str,
        site: str,
        builder: EnvelopeBuilder,
        clock: Clock,
        state_payload: Callable[[str], dict[str, Any]],
        boot_detail: Mapping[str, Any],
        on_message: MessageHandler,
        throttle: PublishThrottle | None = None,
        backoff: Backoff | None = None,
    ) -> None:
        self.broker = broker
        self._password = password
        self.site = site
        self.builder = builder
        self.clock = clock
        self._state_payload = state_payload
        self._boot_detail = dict(boot_detail)
        self._on_message = on_message
        self.throttle = throttle if throttle is not None else PublishThrottle(clock)
        self.backoff = backoff if backoff is not None else Backoff()
        self._client: aiomqtt.Client | None = None
        self._stopping = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._boot_sent = False
        self._ready = asyncio.Event()
        self._last_received_at: datetime | None = None
        self.connect_count = 0
        """接続に成功した回数（観測用）。"""

    # ------------------------------------------------------------ 状態

    @property
    def connected(self) -> bool:
        return self._client is not None

    @property
    def ready(self) -> bool:
        """購読まで終わったか。それまでに request を送ると、request/ack を受け損なう。"""
        return self._ready.is_set()

    async def wait_ready(self) -> None:
        await self._ready.wait()

    @property
    def last_received_at(self) -> datetime | None:
        return self._last_received_at

    @property
    def boot_id(self) -> str:
        return self.builder.boot_id

    @property
    def boot_sent(self) -> bool:
        return self._boot_sent

    def topic(self, kind: str, device_id: str = DEVICE_ID) -> str:
        return TOPIC_FORMAT.format(site=self.site, device_id=device_id, kind=kind)

    def subscriptions(self) -> list[str]:
        return [
            self.topic(KIND_TELEMETRY, "+"),
            self.topic(KIND_EVENT, "+"),
            self.topic(KIND_STATE, "+"),
            self.topic(KIND_REQUEST_ACK),
        ]

    # ------------------------------------------------------------ 電文

    def _offline_state(self) -> Envelope:
        """offline の state。

        接続時に LWT として登録するので seq を進めず peek の値を入れる（#29）。
        """
        return Envelope(
            schema=SCHEMA_NAMES[KIND_STATE],
            msg_id=new_ulid(self.clock),
            device_id=self.builder.device_id,
            seq=self.builder.counter.peek(KIND_STATE),
            boot_id=self.builder.boot_id,
            ts=self.clock.now(),
            ts_source="device",
            payload=self._state_payload("offline"),
        )

    def _will(self) -> aiomqtt.Will:
        return aiomqtt.Will(
            self.topic(KIND_STATE),
            json.dumps(self._offline_state().to_dict()),
            qos=QOS_BY_KIND[KIND_STATE],
            retain=True,
        )

    def _make_client(self) -> aiomqtt.Client:
        return aiomqtt.Client(
            hostname=self.broker.host,
            port=self.broker.port,
            username=DEVICE_ID,
            password=self._password,
            identifier=DEVICE_ID,
            will=self._will(),
            keepalive=MQTT_KEEPALIVE_S,
            max_inflight_messages=MQTT_MAX_IN_FLIGHT,
        )

    async def publish(self, kind: str, payload: Mapping[str, Any]) -> Envelope:
        """kind の電文を組み立てて発行する。つながっていなければ NotConnectedError。"""
        client = self._client
        if client is None:
            raise NotConnectedError("MQTT につながっていない")
        await self.throttle.acquire(kind)
        envelope = self.builder.build(kind, payload)
        await client.publish(
            self.topic(kind),
            json.dumps(envelope.to_dict()),
            qos=QOS_BY_KIND[kind],
            retain=kind in RETAIN_KINDS,
        )
        return envelope

    # ------------------------------------------------------------ 動かす・止める

    def start(self) -> asyncio.Task[None]:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="mqtt-link")
        return self._task

    async def stop(self) -> None:
        """state(offline) を発行して切断する。"""
        self._stopping.set()
        if self._task is not None:
            await self._task
            self._task = None

    async def run(self) -> None:
        while not self._stopping.is_set():
            try:
                async with self._make_client() as client:
                    await self._session(client)
            except aiomqtt.MqttError as exc:
                logger.warning("MQTT の接続が切れた・つながらない: %s", exc)
            finally:
                self._ready.clear()
                if self._client is not None:
                    self._client = None
                    logger.info("MQTT 切断")
            if self._stopping.is_set():
                break
            delay = self.backoff.next()
            logger.info("MQTT 再接続まで %.0f 秒待つ", delay)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), delay)

    async def _session(self, client: aiomqtt.Client) -> None:
        self._client = client
        self.connect_count += 1
        self.backoff.reset()
        logger.info(
            "MQTT 接続（%s:%d、%d 回目）", self.broker.host, self.broker.port, self.connect_count
        )
        await self.publish(KIND_STATE, self._state_payload("online"))
        if not self._boot_sent:
            await self.publish(
                KIND_EVENT, {"code": "BOOT", "severity": "info", "detail": self._boot_detail}
            )
            self._boot_sent = True
            logger.info("BOOT を発行: %s", self._boot_detail)
        for topic in self.subscriptions():
            await client.subscribe(topic, qos=SUBSCRIBE_QOS)
        self._ready.set()

        receiver = asyncio.create_task(self._receive(client))
        stopper = asyncio.create_task(self._stopping.wait())
        try:
            await asyncio.wait({receiver, stopper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopper.cancel()
            if not receiver.done():
                receiver.cancel()
            await asyncio.gather(stopper, return_exceptions=True)
        if receiver.done() and not receiver.cancelled():
            receiver.result()  # 切断なら MqttError を上げて再接続へ
            return
        await asyncio.gather(receiver, return_exceptions=True)
        # 停止：offline の state（retain）を出してから、async with を抜けて DISCONNECT
        try:
            await asyncio.wait_for(
                client.publish(
                    self.topic(KIND_STATE),
                    json.dumps(self._offline_state().to_dict()),
                    qos=QOS_BY_KIND[KIND_STATE],
                    retain=True,
                ),
                SHUTDOWN_PUBLISH_TIMEOUT_S,
            )
            logger.info("state(offline) を発行")
        except (aiomqtt.MqttError, TimeoutError) as exc:
            logger.warning("停止時の state(offline) を発行できない（LWT に任せる）: %s", exc)

    async def _receive(self, client: aiomqtt.Client) -> None:
        async for message in client.messages:
            received_at = self.clock.now()
            self._last_received_at = received_at
            payload = message.payload
            if not isinstance(payload, bytes | bytearray):
                payload = b"" if payload is None else str(payload).encode()
            try:
                self._on_message(message.topic.value, bytes(payload), received_at)
            except Exception:
                logger.exception("受信した電文の処理に失敗: topic=%s", message.topic.value)
