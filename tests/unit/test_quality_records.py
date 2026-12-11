"""保存へ渡す記録とデータ品質（詳細設計 第4章）：種類ごとの保存、時刻ずれの記録、stale。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from iotspec.clock import VirtualClock
from iotspec.profile import PROFILE_DIR

from envmgr.adapters.profiles import ProfileStore
from envmgr.services.ingestor import Ingestor
from envmgr.services.maintenance import Maintenance
from envmgr.services.records import (
    ActuatorRecord,
    ClockSkewRecord,
    DeviceRecord,
    EventRecord,
    ReadingRecord,
)
from envmgr.services.registry import DeviceRegistry
from envmgr.services.writer import DbWriter
from tests.helpers import SITE, T0, build, builder, encode, reading, state_payload, topic
from tests.memory import MemoryRepository
from tests.records import CPP, GW, make_actuator, make_device, make_reading

JSON = dict[str, Any]


class Rig:
    """Ingestor → DbWriter → インメモリの repository をつないだもの。"""

    def __init__(self) -> None:
        self.clock = VirtualClock(T0)
        self.memory = MemoryRepository()
        self.writer = DbWriter(self.memory, self.clock)
        self.registry = DeviceRegistry(ProfileStore(PROFILE_DIR))
        self.ingestor = Ingestor(SITE, self.registry, records=self.writer)
        self.maintenance = Maintenance(self.writer, self.registry, self.clock, T0.tzinfo)  # type: ignore[arg-type]
        self._builders = {d: builder(d, self.clock) for d in (CPP, GW)}

    def send(self, device: str, kind: str, payload: JSON, ts: datetime | None = None) -> JSON:
        message = build(self._builders[device], kind, payload, ts=ts)
        to = "app-01" if kind == "request/ack" else device
        self.ingestor.handle(topic(to, kind), encode(message), self.clock.now())
        return message

    async def skews(self) -> list[ClockSkewRecord]:
        await self.writer.drain()
        return self.memory.skews


@pytest.fixture
def rig() -> Rig:
    return Rig()


# ---------------------------------------------------------------- 保存へ渡す記録


async def test_telemetry_becomes_readings_and_actuators(rig: Rig) -> None:
    rig.send(
        CPP,
        "telemetry",
        {
            "readings": [reading("temp_air", 21.5), reading("soil", 0, "pct", "fault")],
            "actuators": [{"id": "pump", "level": 300, "owner": "manual"}, {"id": "b", "level": 0}],
        },
    )
    await rig.writer.drain()
    common: JSON = {"device_id": CPP, "ts": T0, "received_at": T0}
    assert rig.memory.batches == [
        [
            ReadingRecord(
                channel="temp_air",
                value=21.5,
                quality="good",
                unit="degC",
                boot_id="0000000a",
                **common,
            ),
            ReadingRecord(
                channel="soil",
                value=0.0,
                quality="fault",
                unit="pct",
                boot_id="0000000a",
                **common,
            ),
            ActuatorRecord(actuator_id="pump", level=300, owner="manual", **common),
            ActuatorRecord(actuator_id="b", level=0, owner=None, **common),
        ]
    ]


async def test_event_and_state_are_stored(rig: Rig) -> None:
    payload = {
        "code": "THRESHOLD_HIGH",
        "severity": "warning",
        "channel": "temp_air",
        "value": 31,
        "message": "高い",
        "detail": {"limit": 30},
    }
    message = rig.send(CPP, "event", payload)
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}]
    rig.send(CPP, "state", state_payload("online", channels=channels, bridged_by=GW))
    await rig.writer.drain()
    assert rig.memory.batches == [
        [
            EventRecord(
                msg_id=message["msg_id"],
                device_id=CPP,
                boot_id="0000000a",
                seq=0,
                code="THRESHOLD_HIGH",
                severity="warning",
                ts=T0,
                received_at=T0,
                detail={"limit": 30},
                message="高い",
                channel="temp_air",
                value=31.0,
            ),
            DeviceRecord(
                device_id=CPP,
                status="online",
                boot_id="0000000a",
                mode="auto",
                bridged_by=GW,
                fw_version="test",
                channels=channels,
                actuators=[],
                last_state_at=T0,
                last_seen_at=T0,
            ),
        ]
    ]


async def test_dropped_and_own_messages_are_not_stored(rig: Rig) -> None:
    message = rig.send(CPP, "telemetry", {"readings": [reading("temp_air", 1.0)]})
    rig.ingestor.handle(topic(CPP, "telemetry"), encode(message), T0)  # 重複
    rig.ingestor.handle(topic(CPP, "telemetry"), b"{", T0)
    own = build(builder("app-01", rig.clock), "event", {"code": "BOOT", "severity": "info"})
    rig.ingestor.handle(topic("app-01", "event"), encode(own), T0)
    await rig.writer.drain()
    assert (len(rig.memory.readings), len(rig.memory.event_rows)) == (1, 0)


async def test_late_reading_does_not_update_latest(rig: Rig) -> None:
    rig.clock.advance(60)
    rig.send(CPP, "telemetry", {"readings": [reading("temp_air", 21.5)]})
    rig.send(CPP, "telemetry", {"readings": [reading("temp_air", 9.0)]}, ts=T0)
    await rig.writer.drain()
    assert rig.ingestor.counts["late"] == 1
    assert len(rig.memory.readings) == 2
    assert rig.memory.latest[CPP, "temp_air"].value == 21.5


# ---------------------------------------------------------------- 時刻ずれの記録


async def test_clock_skew_is_recorded_once_an_hour(rig: Rig) -> None:
    """同一機器1時間に1行。それ以外は件数だけ（v0.2.8 #65）。"""
    for minutes in (0, 1, 59):
        rig.clock.set(T0 + timedelta(minutes=minutes, seconds=59 if minutes == 59 else 0))
        ts = rig.clock.now() - timedelta(minutes=10)
        rig.send(CPP, "telemetry", {"readings": [reading("temp_air", 1.0)]}, ts=ts)
    assert rig.ingestor.counts["clock_skew"] == 3
    assert await rig.skews() == [
        ClockSkewRecord(
            device_id=CPP,
            kind="telemetry",
            ts=T0 - timedelta(minutes=10),
            received_at=T0,
            skew_ms=-600_000,
            detected_at=T0,
        )
    ]
    rig.clock.set(T0 + timedelta(hours=1))
    rig.send(CPP, "state", state_payload(), ts=rig.clock.now() + timedelta(minutes=6))
    recorded = await rig.skews()
    assert [(s.kind, s.skew_ms, s.detected_at) for s in recorded[1:]] == [
        ("state", 360_000, T0 + timedelta(hours=1))
    ]
    stored = rig.memory.readings[CPP, "temp_air", T0]
    assert stored.orig_ts == T0 - timedelta(minutes=10)


async def test_gateway_skew_is_recorded_too(rig: Rig) -> None:
    """gw-01 自身の時刻ずれは作品03には判定できないので、作品04が記録する。機器ごとに数える。"""
    ts = T0 - timedelta(minutes=10)
    rig.send(CPP, "event", {"code": "BOOT", "severity": "info"}, ts=ts)
    rig.send(GW, "telemetry", {"readings": [reading("cpu_temp", 50.0)]}, ts=ts)
    rig.send(GW, "telemetry", {"readings": [reading("cpu_temp", 50.0)]}, ts=ts)
    assert rig.ingestor.counts["clock_skew"] == 3
    assert [(s.device_id, s.kind) for s in await rig.skews()] == [
        (CPP, "event"),
        (GW, "telemetry"),
    ]


async def test_restored_finding_keeps_the_hour_across_a_restart(rig: Rig) -> None:
    ts = T0 - timedelta(minutes=10)
    rig.send(CPP, "event", {"code": "BOOT", "severity": "info"}, ts=ts)
    again = Rig()
    again.ingestor.restore_findings(await rig.skews())
    again.clock.advance(1800)
    again.send(CPP, "event", {"code": "BOOT", "severity": "info"}, ts=ts)
    assert again.ingestor.counts["clock_skew"] == 1
    assert await again.skews() == []


# ---------------------------------------------------------------- stale


async def test_stale_transitions_are_counted(rig: Rig) -> None:
    """周期の3倍を超えたら stale。変わった回数だけ数え、新しい値が来たら解ける。"""
    channels = [{"channel": "temp_air", "unit": "degC", "period_ms": 10_000}]
    rig.send(CPP, "state", state_payload(channels=channels))
    rig.send(CPP, "telemetry", {"readings": [reading("temp_air", 1.0), reading("soil", 1.0)]})
    record = rig.registry.get(CPP)
    assert record is not None

    async def check(seconds: float) -> int:
        rig.clock.set(T0 + timedelta(seconds=seconds))
        await rig.maintenance.check_stale(rig.clock.now())
        return rig.registry.stale_transitions

    assert await check(30) == 0  # ちょうど3倍はまだ
    assert await check(30.001) == 2  # state の10秒（temp_air）とプロファイルの10秒（soil）
    assert record.stale == {"temp_air", "soil"}
    assert await check(35) == 2  # stale のまま：数えない
    rig.send(CPP, "telemetry", {"readings": [reading("temp_air", 2.0)]})
    assert record.stale == {"soil"}
    assert await check(40) == 2
    assert await check(70) == 3


async def test_unknown_period_is_not_judged(rig: Rig) -> None:
    rig.send(GW, "telemetry", {"readings": [reading("nazo", 1.0)]})
    rig.clock.advance(timedelta(days=1))
    await rig.maintenance.check_stale(rig.clock.now())
    assert rig.registry.stale_transitions == 0
    assert rig.registry.is_stale(GW, "nazo", T0, rig.clock.now()) is None


def test_restored_state_and_already_stale_channels(rig: Rig) -> None:
    """起動時に読み戻した時点で止まっているチャネルは、切り替わりに数えない。"""
    now = T0 + timedelta(hours=1)
    rig.registry.restore(
        [make_device()],
        [make_reading(), make_reading(now, channel="lux")],
        [make_actuator(level=5, owner="rule")],
        now,
    )
    record = rig.registry.get(CPP)
    assert record is not None
    assert record.stale == {"temp_air"}
    assert rig.registry.check_stale(now) == 0
    assert rig.registry.status(CPP) == "online"
    assert (record.actuators["fan_main"].level, record.actuators["fan_main"].owner) == (5, "rule")
    assert record.latest["lux"].ts == now
