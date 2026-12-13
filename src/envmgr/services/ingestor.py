"""Ingestor：受信した電文の検証と品質判定（詳細設計 第4章、共通仕様 第5章）。

判定の順序：
1. JSON として読めない → 捨てる（json_invalid）
2. Schema 違反・未知の schema → 捨てる（schema_invalid）
3. トピックの device_id・kind とエンベロープが合わない → 捨てる（topic_mismatch）
4. status: offline の state → 重複・欠損・遅延の判定から外し、必ず受け入れる
5. 重複（device_id, boot_id, kind, seq。発信元・kind ごとに直近1,024個）→ 捨てる（duplicates）
6. 欠損：同じ boot_id 内の seq の飛びを数える（gaps）。値は捨てない
7. 時刻ずれ：ts_source: device で受信時刻との差が±5分超 → ts を受信時刻に置き換え、
   元の ts を orig_ts に残す（clock_skew）。CLOCK_SKEW は MQTT に発行しない（v0.2.8 #65）
8. 遅延到着：ts が受信時刻より周期の3倍超（5分以内）過去 → 最新値を更新しない（late）
9. 通ったものを種類ごとに処理する

自分の電文（トピックの device_id が app-01。request/ack を除く）は判定の対象にしない。
telemetry・event・state と時刻ずれの記録（同一機器1時間に1行）は RecordSink（DbWriter）へ渡す。
request/ack は DbWriter を経ずに RequestAckSink（RequestTracker）へ渡す。
"""

from __future__ import annotations

import json
import logging
import math
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Final, Literal, Protocol

from iotspec.constants import (
    CLOCK_SKEW_EVENT_INTERVAL_S,
    DEVICE_GW_01,
    KIND_EVENT,
    KIND_REQUEST_ACK,
    KIND_STATE,
    KIND_TELEMETRY,
    KINDS,
    TOPIC_MAJOR_VERSION,
    TOPIC_ROOT,
    UINT32_MAX,
)
from iotspec.dedup import SeqDedupWindow, exempt_from_seq_checks
from iotspec.envelope import Envelope, InvalidMessageError
from iotspec.quality import classify_clock_skew, classify_late

from envmgr.constants import DEVICE_ID
from envmgr.services.ports import RecordSink
from envmgr.services.records import (
    ActuatorRecord,
    ClockSkewRecord,
    DeviceRecord,
    EventRecord,
    ReadingRecord,
    Record,
)
from envmgr.services.registry import DeviceRegistry

__all__ = [
    "COUNTER_NAMES",
    "INGEST_COUNTER_NAMES",
    "IngestResult",
    "Ingestor",
    "LoggingRequestAckSink",
    "RequestAckSink",
    "parse_topic",
]

logger = logging.getLogger(__name__)

DropReason = Literal["json_invalid", "schema_invalid", "topic_mismatch", "duplicates"]

COUNTER_NAMES: Final[tuple[str, ...]] = (
    "json_invalid",
    "schema_invalid",
    "topic_mismatch",
    "duplicates",
    "gaps",
    "clock_skew",
    "late",
    "stale_transitions",
    "queue_dropped",
)
"""/health に出す件数（第4章「件数の公開」）。

stale_transitions は DeviceRegistry、queue_dropped は DbWriter が数え、/health でまとめる。
"""
INGEST_COUNTER_NAMES: Final = COUNTER_NAMES[:-2]
"""このうち Ingestor が数えるもの。"""

SYSTEM_MODE_CHANGED: Final = "SYSTEM_MODE_CHANGED"

_SEQ_MODULO = UINT32_MAX + 1
_HALF_SEQ_RANGE = _SEQ_MODULO // 2
_SENDER_CHECKED_KINDS = frozenset({KIND_TELEMETRY, KIND_EVENT, KIND_STATE})
"""トピックの device_id が発信元（エンベロープの device_id）であるべき kind（第2章）。"""


class RequestAckSink(Protocol):
    """request/ack の受け口（RequestTracker）。"""

    def on_request_ack(self, envelope: Envelope, received_at: datetime) -> None: ...


class LoggingRequestAckSink:
    """request/ack をログに出して捨てる（RequestTracker を使わないテストの既定）。"""

    def on_request_ack(self, envelope: Envelope, received_at: datetime) -> None:
        payload = envelope.payload
        logger.info(
            "request/ack を受信: request_id=%s status=%s reason=%s",
            payload.get("request_id"),
            payload.get("status"),
            payload.get("reason"),
        )


def _ignore(event: EventRecord) -> None:
    """event の通知先の既定（何もしない）。"""


class _NullSink:
    """保存しない（単体テスト用の既定）。"""

    def put(self, records: Sequence[Record]) -> None:
        return None


def parse_topic(topic: str) -> tuple[str, str, str] | None:
    """'iot/v1/{site}/{device_id}/{kind}' → (site, device_id, kind)。形が違えば None。"""
    parts = topic.split("/")
    if len(parts) < 5 or parts[0] != TOPIC_ROOT or parts[1] != TOPIC_MAJOR_VERSION:
        return None
    kind = "/".join(parts[4:])
    if kind not in KINDS or not parts[2] or not parts[3]:
        return None
    return parts[2], parts[3], kind


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"有限の数ではない: {text[:32]}")
    return value


def _finite_int(text: str) -> int:
    _finite(text)
    return int(text)


def _load_json(payload: bytes) -> Any:
    """JSON として読む。NaN・Infinity（JSON の文法にない）と、倍精度に収まらない数は ValueError。

    json.loads の既定はこれらを受け入れるが、DB と応答の JSON に入れられず、1件のために
    同じバッチのほかの計測値まで書けなくなる。
    """
    return json.loads(payload, parse_constant=_finite, parse_float=_finite, parse_int=_finite_int)


@dataclass(frozen=True)
class IngestResult:
    """1通の判定の結果。dropped が None なら受け入れた。"""

    envelope: Envelope | None = None
    dropped: DropReason | None = None
    own: bool = False
    """自分の電文で、判定の対象にしなかった。"""
    orig_ts: datetime | None = None
    """時刻ずれで ts を置き換えたときの元の ts。"""
    gaps: int = 0
    late_channels: frozenset[str] = field(default_factory=frozenset)

    @property
    def accepted(self) -> bool:
        return self.envelope is not None and self.dropped is None


class _GapCounter:
    """発信元・kind ごとに、同じ boot_id の中で最後に見た seq を覚えて飛びを数える。"""

    def __init__(self) -> None:
        self._last: dict[tuple[str, str], tuple[str, int]] = {}

    def observe(self, device_id: str, kind: str, boot_id: str, seq: int) -> int:
        key = (device_id, kind)
        previous = self._last.get(key)
        if previous is None or previous[0] != boot_id:
            self._last[key] = (boot_id, seq)
            return 0
        step = (seq - previous[1]) % _SEQ_MODULO
        if step == 0 or step >= _HALF_SEQ_RANGE:
            return 0  # 前より古い seq（順序の入れ替わり）。最後の値は進めない
        self._last[key] = (boot_id, seq)
        return step - 1


class Ingestor:
    def __init__(
        self,
        site: str,
        registry: DeviceRegistry,
        ack_sink: RequestAckSink | None = None,
        *,
        records: RecordSink | None = None,
        on_event: Callable[[EventRecord], None] = _ignore,
        own_device_id: str = DEVICE_ID,
    ) -> None:
        self.site = site
        self.registry = registry
        self.ack_sink: RequestAckSink = (
            ack_sink if ack_sink is not None else LoggingRequestAckSink()
        )
        self.records: RecordSink = records if records is not None else _NullSink()
        self.on_event = on_event
        """受け入れた event を渡す先（Notifier）。"""
        self.own_device_id = own_device_id
        self.counts: Counter[str] = Counter({name: 0 for name in INGEST_COUNTER_NAMES})
        self._dedup = SeqDedupWindow()
        self._gaps = _GapCounter()
        self._last_finding: dict[str, datetime] = {}
        """機器ごとの、最後に clock_skew_findings に記録した時刻。"""

    def restore_findings(self, findings: Iterable[ClockSkewRecord]) -> None:
        """再起動をまたいでも1時間に1行になるよう、前回までの記録の時刻を読み戻す。"""
        for finding in findings:
            self._last_finding[finding.device_id] = finding.detected_at

    def _record_skew(self, device_id: str, kind: str, ts: datetime, received_at: datetime) -> None:
        last = self._last_finding.get(device_id)
        # 時計が戻ったときに記録が止まらないよう、差の大きさで見る
        if last is not None and abs(received_at - last) < timedelta(
            seconds=CLOCK_SKEW_EVENT_INTERVAL_S
        ):
            return
        self._last_finding[device_id] = received_at
        self.records.put(
            [
                ClockSkewRecord(
                    device_id=device_id,
                    kind=kind,
                    ts=ts,
                    received_at=received_at,
                    skew_ms=(ts - received_at) // timedelta(milliseconds=1),
                    detected_at=received_at,
                )
            ]
        )

    def snapshot_counts(self) -> dict[str, int]:
        return {name: self.counts[name] for name in INGEST_COUNTER_NAMES}

    def _drop(self, reason: DropReason, topic: str, detail: object) -> IngestResult:
        self.counts[reason] += 1
        logger.debug("捨てた（%s）: topic=%s %s", reason, topic, detail)
        return IngestResult(dropped=reason)

    def handle(self, topic: str, payload: bytes, received_at: datetime) -> IngestResult:
        parsed = parse_topic(topic)
        if parsed is not None and parsed[1] == self.own_device_id and parsed[2] != KIND_REQUEST_ACK:
            return IngestResult(own=True)

        # 1. JSON
        try:
            message = _load_json(payload)
        except (ValueError, RecursionError) as exc:
            return self._drop("json_invalid", topic, exc)

        # 2. Schema
        if not isinstance(message, dict):
            return self._drop("schema_invalid", topic, "JSON オブジェクトではない")
        try:
            envelope = Envelope.from_dict(message)
        except InvalidMessageError as exc:
            return self._drop("schema_invalid", topic, exc.errors)

        # 3. トピックとエンベロープの一致
        if parsed is None or parsed[0] != self.site or parsed[2] != envelope.kind:
            return self._drop("topic_mismatch", topic, envelope.schema)
        topic_device, kind = parsed[1], parsed[2]
        if kind in _SENDER_CHECKED_KINDS and topic_device != envelope.device_id:
            return self._drop("topic_mismatch", topic, envelope.device_id)
        if kind == KIND_REQUEST_ACK and topic_device != self.own_device_id:
            return self._drop("topic_mismatch", topic, topic_device)

        # 4. offline の state は判定から外して必ず受け入れる
        if exempt_from_seq_checks(message):
            return self._dispatch(IngestResult(envelope=envelope), received_at)

        # 5. 重複
        if not self._dedup.accept(message, kind):
            return self._drop("duplicates", topic, (envelope.device_id, envelope.seq))

        # 6. 欠損
        gaps = self._gaps.observe(envelope.device_id, kind, envelope.boot_id, envelope.seq)
        self.counts["gaps"] += gaps

        # 7. 時刻ずれ（ts を受信時刻に置き換え、元の ts を残す。MQTT には何も出さない）
        orig_ts: datetime | None = None
        if (
            envelope.ts_source == "device"
            and classify_clock_skew(envelope.ts, received_at) == "skew"
        ):
            orig_ts = envelope.ts
            envelope = replace(envelope, ts=received_at, ts_source="gateway")
            self.counts["clock_skew"] += 1
            self._record_skew(envelope.device_id, kind, orig_ts, received_at)
            logger.debug(
                "時刻ずれ: device_id=%s kind=%s ts=%s received_at=%s",
                envelope.device_id,
                kind,
                orig_ts,
                received_at,
            )

        # 8. 遅延到着（telemetry のチャネルごと。周期が分からないチャネルは判定しない）
        late: set[str] = set()
        if kind == KIND_TELEMETRY:
            for reading in envelope.payload.get("readings", []):
                channel = str(reading["channel"])
                period = self.registry.period_ms(envelope.device_id, channel)
                if period is not None and classify_late(envelope.ts, received_at, period) == "late":
                    late.add(channel)
                    self.counts["late"] += 1

        result = IngestResult(
            envelope=envelope, orig_ts=orig_ts, gaps=gaps, late_channels=frozenset(late)
        )
        return self._dispatch(result, received_at)

    def _apply_mode_change(self, envelope: Envelope) -> None:
        payload = envelope.payload
        if payload["code"] != SYSTEM_MODE_CHANGED or envelope.device_id != DEVICE_GW_01:
            return
        mode = (payload.get("detail") or {}).get("to")
        if isinstance(mode, str):
            self.registry.apply_system_mode(envelope.device_id, mode)

    # 9. 種類ごとの処理
    def _dispatch(self, result: IngestResult, received_at: datetime) -> IngestResult:
        envelope = result.envelope
        assert envelope is not None
        kind = envelope.kind
        if kind == KIND_TELEMETRY:
            self.registry.apply_telemetry(envelope, received_at, result.late_channels)
            self.records.put(_telemetry_records(result, envelope, received_at))
        elif kind == KIND_STATE:
            self.registry.apply_state(envelope, received_at)
            self.records.put([_device_record(envelope, received_at)])
        elif kind == KIND_EVENT:
            self.registry.note_seen(envelope, received_at)
            self._apply_mode_change(envelope)
            event = _event_record(result, envelope, received_at)
            self.records.put([event])
            self.on_event(event)
        elif kind == KIND_REQUEST_ACK:
            self.ack_sink.on_request_ack(envelope, received_at)
        return result


def _telemetry_records(
    result: IngestResult, envelope: Envelope, received_at: datetime
) -> list[Record]:
    records: list[Record] = [
        ReadingRecord(
            device_id=envelope.device_id,
            channel=str(reading["channel"]),
            ts=envelope.ts,
            value=float(reading["value"]),
            quality=str(reading["quality"]),
            unit=str(reading["unit"]),
            received_at=received_at,
            boot_id=envelope.boot_id,
            orig_ts=result.orig_ts,
            late=str(reading["channel"]) in result.late_channels,
        )
        for reading in envelope.payload.get("readings", [])
    ]
    for actuator in envelope.payload.get("actuators", []):
        owner = actuator.get("owner")
        records.append(
            ActuatorRecord(
                device_id=envelope.device_id,
                actuator_id=str(actuator["id"]),
                level=int(actuator["level"]),
                owner=None if owner is None else str(owner),
                ts=envelope.ts,
                received_at=received_at,
            )
        )
    return records


def _device_record(envelope: Envelope, received_at: datetime) -> DeviceRecord:
    payload = envelope.payload
    bridged_by = payload.get("bridged_by")
    return DeviceRecord(
        device_id=envelope.device_id,
        status=str(payload["status"]),
        boot_id=envelope.boot_id,
        mode=str(payload["mode"]),
        bridged_by=None if bridged_by is None else str(bridged_by),
        fw_version=str(payload["fw_version"]),
        channels=list(payload.get("channels", [])),
        actuators=list(payload.get("actuators", [])),
        last_state_at=received_at,
        last_seen_at=received_at,
    )


def _event_record(result: IngestResult, envelope: Envelope, received_at: datetime) -> EventRecord:
    payload = envelope.payload
    value = payload.get("value")
    return EventRecord(
        msg_id=envelope.msg_id,
        device_id=envelope.device_id,
        boot_id=envelope.boot_id,
        seq=envelope.seq,
        code=str(payload["code"]),
        severity=str(payload["severity"]),
        ts=envelope.ts,
        received_at=received_at,
        detail=payload.get("detail"),
        message=payload.get("message"),
        channel=payload.get("channel"),
        value=None if value is None else float(value),
        orig_ts=result.orig_ts,
    )
