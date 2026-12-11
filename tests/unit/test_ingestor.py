"""Ingestor の判定 1〜8（詳細設計 第4章、共通仕様 第5章）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from iotspec.clock import VirtualClock, format_ts
from iotspec.envelope import Envelope
from iotspec.profile import PROFILE_DIR

from envmgr.adapters.profiles import ProfileStore
from envmgr.services.ingestor import INGEST_COUNTER_NAMES, Ingestor, parse_topic
from envmgr.services.registry import DeviceRegistry
from tests.helpers import (
    SITE,
    build,
    builder,
    encode,
    reading,
    state_payload,
    topic,
    virtual_clock,
)

CPP = "mcu-cpp-01"


class RecordingSink:
    def __init__(self) -> None:
        self.acks: list[Envelope] = []

    def on_request_ack(self, envelope: Envelope, received_at: datetime) -> None:
        self.acks.append(envelope)


@pytest.fixture
def clock() -> VirtualClock:
    return virtual_clock()


@pytest.fixture
def registry() -> DeviceRegistry:
    return DeviceRegistry(ProfileStore(PROFILE_DIR))


@pytest.fixture
def sink() -> RecordingSink:
    return RecordingSink()


@pytest.fixture
def ingestor(registry: DeviceRegistry, sink: RecordingSink) -> Ingestor:
    return Ingestor(SITE, registry, sink)


def telemetry(value: float = 25.0, channel: str = "temp_air") -> dict[str, Any]:
    return {"readings": [reading(channel, value)]}


def other_counts(ingestor: Ingestor, *names: str) -> dict[str, int]:
    return {k: v for k, v in ingestor.snapshot_counts().items() if k not in names}


def test_parse_topic() -> None:
    assert parse_topic("iot/v1/home/gw-01/state") == ("home", "gw-01", "state")
    assert parse_topic("iot/v1/home/app-01/request/ack") == ("home", "app-01", "request/ack")
    assert parse_topic("iot/v2/home/gw-01/state") is None
    assert parse_topic("iot/v1/home/gw-01/unknown") is None
    assert parse_topic("iot/v1/home") is None


def test_counters_start_at_zero(ingestor: Ingestor) -> None:
    assert ingestor.snapshot_counts() == dict.fromkeys(INGEST_COUNTER_NAMES, 0)


# ---------------------------------------------------------------- 1〜3：捨てるもの


@pytest.mark.parametrize("payload", [b"{not json", b"\xff\xfe", b""])
def test_1_json_invalid(ingestor: Ingestor, clock: VirtualClock, payload: bytes) -> None:
    result = ingestor.handle(topic(CPP, "telemetry"), payload, clock.now())
    assert result.dropped == "json_invalid"
    assert ingestor.counts["json_invalid"] == 1
    assert other_counts(ingestor, "json_invalid") == dict.fromkeys(
        set(INGEST_COUNTER_NAMES) - {"json_invalid"}, 0
    )


@pytest.mark.parametrize(
    "number", ["NaN", "Infinity", "-Infinity", "1e999", "1" + "0" * 400, "9" * 5000]
)
def test_1_numbers_that_cannot_be_stored_are_json_invalid(
    ingestor: Ingestor, clock: VirtualClock, number: str
) -> None:
    """1件の NaN などで、同じバッチのほかの計測値が書けなくなるのを防ぐ。"""
    message = build(builder(CPP, clock), "telemetry", {"readings": [reading("temp_air", 12345.5)]})
    payload = encode(message).replace(b"12345.5", number.encode())
    assert ingestor.handle(topic(CPP, "telemetry"), payload, clock.now()).dropped == "json_invalid"


def test_2_schema_invalid(ingestor: Ingestor, clock: VirtualClock) -> None:
    message = build(builder(CPP, clock), "telemetry", telemetry())
    del message["boot_id"]
    unknown = build(builder(CPP, clock), "telemetry", telemetry())
    unknown["schema"] = "iot.v9.telemetry"
    for bad in (message, unknown, [1, 2, 3]):
        result = ingestor.handle(topic(CPP, "telemetry"), json.dumps(bad).encode(), clock.now())
        assert result.dropped == "schema_invalid"
    assert ingestor.counts["schema_invalid"] == 3


@pytest.mark.parametrize(
    "wrong_topic",
    [
        topic("mcu-c-01", "telemetry"),  # device_id が違う
        topic(CPP, "event"),  # kind が違う
        topic(CPP, "telemetry", site="other"),  # site が違う
        "iot/v1/home/mcu-cpp-01",  # 形が違う
    ],
)
def test_3_topic_mismatch(ingestor: Ingestor, clock: VirtualClock, wrong_topic: str) -> None:
    message = build(builder(CPP, clock), "telemetry", telemetry())
    result = ingestor.handle(wrong_topic, encode(message), clock.now())
    assert result.dropped == "topic_mismatch"
    assert ingestor.counts["topic_mismatch"] == 1


def test_request_ack_topic_names_the_destination(
    ingestor: Ingestor, clock: VirtualClock, sink: RecordingSink
) -> None:
    """request/ack のトピックの device_id は宛先（app-01）で、発信元は gw-01（第2章）。"""
    ack = {"request_id": "01JD3S0000000000000000000A", "status": "rejected", "reason": "busy"}
    message = build(builder("gw-01", clock), "request/ack", ack)
    result = ingestor.handle(topic("app-01", "request/ack"), encode(message), clock.now())
    assert result.accepted
    assert [e.payload["request_id"] for e in sink.acks] == [ack["request_id"]]

    other = ingestor.handle(topic("mcu-cpp-01", "request/ack"), encode(message), clock.now())
    assert other.dropped == "topic_mismatch"


def test_own_messages_are_not_judged(ingestor: Ingestor, clock: VirtualClock) -> None:
    """自分の電文（retain の state など）は判定の対象にしない。"""
    result = ingestor.handle(topic("app-01", "state"), b"anything", clock.now())
    assert result.own and not result.accepted
    assert ingestor.snapshot_counts() == dict.fromkeys(INGEST_COUNTER_NAMES, 0)


# ---------------------------------------------------------------- 4：offline の state


def test_4_offline_state_is_exempt_from_seq_checks(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock
) -> None:
    b = builder(CPP, clock)
    online = build(b, "state", state_payload("online"))
    ingestor.handle(topic(CPP, "state"), encode(online), clock.now())
    # seq の判定から外れることを見るため、online と同じ seq（判定すれば重複）にし、2回送る
    offline = build(b, "state", state_payload("offline"), seq=online["seq"])
    for _ in range(2):
        clock.advance(1)
        result = ingestor.handle(topic(CPP, "state"), encode(offline), clock.now())
        assert result.accepted
    assert registry.status(CPP) == "offline"
    assert ingestor.counts["duplicates"] == 0
    assert ingestor.counts["gaps"] == 0


def test_4_offline_state_with_old_ts_is_accepted(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock
) -> None:
    """LWT の ts は接続時刻なので古いが、遅延・時刻ずれの判定から外す。"""
    offline = build(
        builder(CPP, clock), "state", state_payload("offline"), ts=clock.now() - timedelta(hours=2)
    )
    result = ingestor.handle(topic(CPP, "state"), encode(offline), clock.now())
    assert result.accepted and result.orig_ts is None
    assert ingestor.counts["clock_skew"] == 0
    assert registry.status(CPP) == "offline"


# ---------------------------------------------------------------- 5〜6：重複と欠損


def test_5_duplicate_is_dropped(ingestor: Ingestor, clock: VirtualClock) -> None:
    message = encode(build(builder(CPP, clock), "telemetry", telemetry()))
    assert ingestor.handle(topic(CPP, "telemetry"), message, clock.now()).accepted
    assert ingestor.handle(topic(CPP, "telemetry"), message, clock.now()).dropped == "duplicates"
    assert ingestor.counts["duplicates"] == 1


def test_5_same_seq_in_new_boot_is_not_duplicate(ingestor: Ingestor, clock: VirtualClock) -> None:
    first = build(builder(CPP, clock, "0000000a"), "telemetry", telemetry())
    second = build(builder(CPP, clock, "0000000b"), "telemetry", telemetry())
    assert first["seq"] == second["seq"] == 0
    assert ingestor.handle(topic(CPP, "telemetry"), encode(first), clock.now()).accepted
    assert ingestor.handle(topic(CPP, "telemetry"), encode(second), clock.now()).accepted
    assert ingestor.counts["duplicates"] == 0


def test_5_seq_is_per_kind(ingestor: Ingestor, clock: VirtualClock) -> None:
    b = builder(CPP, clock)
    tele = build(b, "telemetry", telemetry())
    event = build(b, "event", {"code": "BOOT", "severity": "info"})
    assert tele["seq"] == event["seq"] == 0
    assert ingestor.handle(topic(CPP, "telemetry"), encode(tele), clock.now()).accepted
    assert ingestor.handle(topic(CPP, "event"), encode(event), clock.now()).accepted


def test_6_gaps_count_missing_seqs_and_keep_the_value(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock
) -> None:
    b = builder(CPP, clock)
    for seq in (0, 1, 5, 6, 9):
        message = build(b, "telemetry", telemetry(float(seq)), seq=seq)
        result = ingestor.handle(topic(CPP, "telemetry"), encode(message), clock.now())
        assert result.accepted
    assert ingestor.counts["gaps"] == 3 + 2  # 2〜4 と 7〜8
    record = registry.get(CPP)
    assert record is not None and record.latest["temp_air"].value == 9.0


def test_6_reordered_seq_is_not_a_gap(ingestor: Ingestor, clock: VirtualClock) -> None:
    b = builder(CPP, clock)
    for seq in (0, 2, 1, 3):
        ingestor.handle(
            topic(CPP, "telemetry"),
            encode(build(b, "telemetry", telemetry(), seq=seq)),
            clock.now(),
        )
    assert ingestor.counts["gaps"] == 1


def test_6_new_boot_resets_gap_tracking(ingestor: Ingestor, clock: VirtualClock) -> None:
    old = build(builder(CPP, clock, "0000000a"), "telemetry", telemetry(), seq=100)
    new = build(builder(CPP, clock, "0000000b"), "telemetry", telemetry(), seq=0)
    ingestor.handle(topic(CPP, "telemetry"), encode(old), clock.now())
    ingestor.handle(topic(CPP, "telemetry"), encode(new), clock.now())
    assert ingestor.counts["gaps"] == 0


def test_6_seq_wraps_around_uint32(ingestor: Ingestor, clock: VirtualClock) -> None:
    b = builder(CPP, clock)
    for seq in (0xFFFF_FFFE, 0xFFFF_FFFF, 1):
        ingestor.handle(
            topic(CPP, "telemetry"),
            encode(build(b, "telemetry", telemetry(), seq=seq)),
            clock.now(),
        )
    assert ingestor.counts["gaps"] == 1  # 0 が欠けた


# ---------------------------------------------------------------- 7：時刻ずれ


@pytest.mark.parametrize("offset_s", [-301, 301, 600])
def test_7_clock_skew_replaces_ts_and_keeps_orig_ts(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock, offset_s: int
) -> None:
    skewed = clock.now() + timedelta(seconds=offset_s)
    message = build(builder(CPP, clock), "telemetry", telemetry(), ts=skewed)
    result = ingestor.handle(topic(CPP, "telemetry"), encode(message), clock.now())
    assert result.accepted
    assert result.envelope is not None
    assert result.envelope.ts == clock.now()
    assert result.envelope.ts_source == "gateway"
    assert result.orig_ts == skewed
    assert ingestor.counts["clock_skew"] == 1
    assert ingestor.counts["late"] == 0  # 置き換えた ts は受信時刻なので遅延ではない
    record = registry.get(CPP)
    assert record is not None and record.latest["temp_air"].ts == clock.now()


def test_7_exactly_five_minutes_is_not_skew(ingestor: Ingestor, clock: VirtualClock) -> None:
    message = build(
        builder(CPP, clock),
        "event",
        {"code": "BOOT", "severity": "info"},
        ts=clock.now() + timedelta(minutes=5),
    )
    result = ingestor.handle(topic(CPP, "event"), encode(message), clock.now())
    assert result.orig_ts is None and ingestor.counts["clock_skew"] == 0


def test_7_gateway_ts_is_not_judged(ingestor: Ingestor, clock: VirtualClock) -> None:
    message = build(
        builder("mcu-c-01", clock),
        "event",
        {"code": "BOOT", "severity": "info"},
        ts=clock.now() - timedelta(hours=1),
        ts_source="gateway",
    )
    result = ingestor.handle(topic("mcu-c-01", "event"), encode(message), clock.now())
    assert result.accepted and result.orig_ts is None
    assert ingestor.counts["clock_skew"] == 0


def test_7_clock_skew_has_no_side_effect_but_counting(
    ingestor: Ingestor, sink: RecordingSink, clock: VirtualClock
) -> None:
    """時刻ずれでも CLOCK_SKEW を発行しない（v0.2.8 #65）。

    Ingestor は発行の手段を持たない。判定の結果は件数（と P2 からの記録）にだけ現れ、
    request/ack の受け口などほかへは何も流れない。
    MQTT に出ないことは結合テストと契約テストで確かめる。
    """
    skewed = clock.now() - timedelta(minutes=10)
    message = build(builder(CPP, clock), "telemetry", telemetry(), ts=skewed)
    result = ingestor.handle(topic(CPP, "telemetry"), encode(message), clock.now())
    assert result.accepted and result.orig_ts == skewed
    assert sink.acks == []
    assert not hasattr(ingestor, "link") and not hasattr(ingestor, "publish")


# ---------------------------------------------------------------- 8：遅延到着


def test_8_late_value_does_not_update_latest(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock
) -> None:
    b = builder(CPP, clock)
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}]
    ingestor.handle(
        topic(CPP, "state"),
        encode(build(b, "state", state_payload(channels=channels))),
        clock.now(),
    )
    fresh = build(b, "telemetry", telemetry(25.0))
    ingestor.handle(topic(CPP, "telemetry"), encode(fresh), clock.now())

    clock.advance(10)
    # 周期 2秒の3倍（6秒）を超えて過去、5分以内 → 遅延
    late = build(b, "telemetry", telemetry(20.0), ts=clock.now() - timedelta(seconds=7))
    result = ingestor.handle(topic(CPP, "telemetry"), encode(late), clock.now())
    assert result.accepted
    assert result.late_channels == frozenset({"temp_air"})
    assert ingestor.counts["late"] == 1
    record = registry.get(CPP)
    assert record is not None and record.latest["temp_air"].value == 25.0

    on_time = build(b, "telemetry", telemetry(26.0), ts=clock.now() - timedelta(seconds=6))
    ingestor.handle(topic(CPP, "telemetry"), encode(on_time), clock.now())
    assert record.latest["temp_air"].value == 26.0
    assert ingestor.counts["late"] == 1


def test_8_period_falls_back_to_profile(ingestor: Ingestor, clock: VirtualClock) -> None:
    """state をまだ受けていなければ、周期はプロファイル（profiles/mcu-cpp-01.yaml）から取る。"""
    store = ProfileStore(PROFILE_DIR)
    period = store.period_ms(CPP, "temp_air")
    assert period is not None
    age = timedelta(milliseconds=period * 3) + timedelta(milliseconds=1)
    message = build(builder(CPP, clock), "telemetry", telemetry(), ts=clock.now() - age)
    result = ingestor.handle(topic(CPP, "telemetry"), encode(message), clock.now())
    assert result.late_channels == frozenset({"temp_air"})


def test_8_unknown_period_is_not_judged(ingestor: Ingestor, clock: VirtualClock) -> None:
    message = build(
        builder("mcu-cpp-02", clock),
        "telemetry",
        telemetry(),
        ts=clock.now() - timedelta(minutes=4),
    )
    result = ingestor.handle(topic("mcu-cpp-02", "telemetry"), encode(message), clock.now())
    assert result.accepted and result.late_channels == frozenset()


def test_unknown_profile_dir_has_no_periods(tmp_path: Path) -> None:
    store = ProfileStore(tmp_path)
    assert store.get(CPP) is None
    assert store.period_ms(CPP, "temp_air") is None
    (tmp_path / "broken.yaml").write_text("device_id: [")
    assert store.get("broken") is None
    with pytest.raises(FileNotFoundError):
        store.require("app-01")


# ---------------------------------------------------------------- 9：種類ごとの処理


def test_9_telemetry_updates_actuators_and_device_state(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock
) -> None:
    payload = {
        "readings": [reading("temp_air", 24.5)],
        "actuators": [
            {"id": "fan_main", "level": 300, "owner": "manual"},
            {"id": "pump", "level": 0},
        ],
        "device_state": "RUN",
    }
    message = build(builder(CPP, clock), "telemetry", payload)
    ingestor.handle(topic(CPP, "telemetry"), encode(message), clock.now())
    record = registry.get(CPP)
    assert record is not None
    assert record.actuators["fan_main"].level == 300
    assert record.actuators["fan_main"].owner == "manual"
    assert record.actuators["pump"].owner is None
    assert record.device_state == "RUN"
    assert record.last_seen_at == clock.now()


def test_9_event_marks_device_seen(
    ingestor: Ingestor, registry: DeviceRegistry, clock: VirtualClock
) -> None:
    message = build(builder(CPP, clock), "event", {"code": "SENSOR_FAULT", "severity": "critical"})
    ingestor.handle(topic(CPP, "event"), encode(message), clock.now())
    record = registry.get(CPP)
    assert record is not None and record.last_seen_at == clock.now()
    assert registry.status(CPP) == "unknown"  # state を受けていない


def test_received_ts_is_formatted(clock: VirtualClock) -> None:
    assert format_ts(clock.now()).endswith("Z")
