"""保存する記録を作る関数（DB・DbWriter・repository のテスト用）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import Any

from envmgr.adapters.db.time import to_ms
from envmgr.domain.schedules import DAYS, Action, Condition, Day, Definition, Trigger
from envmgr.services.records import (
    ActuatorRecord,
    ClockSkewRecord,
    DeviceRecord,
    EventRecord,
    ReadingRecord,
    RequestRecord,
)
from tests.helpers import T0

CPP, GW = "mcu-cpp-01", "gw-01"


def at(seconds: float = 0) -> datetime:
    return T0 + timedelta(seconds=seconds)


def make_reading(
    ts: datetime = T0, value: float = 1.0, channel: str = "temp_air", **changes: Any
) -> ReadingRecord:
    fields: dict[str, Any] = {
        "device_id": CPP,
        "channel": channel,
        "ts": ts,
        "value": value,
        "quality": "good",
        "unit": "degC",
        "received_at": ts,
        "boot_id": "0000000a",
    }
    return ReadingRecord(**{**fields, **changes})


def make_event(ts: datetime = T0, msg_id: str = "e1", **changes: Any) -> EventRecord:
    fields: dict[str, Any] = {
        "msg_id": msg_id,
        "device_id": CPP,
        "boot_id": "0000000a",
        "seq": 0,
        "code": "BOOT",
        "severity": "info",
        "ts": ts,
        "received_at": ts,
    }
    return EventRecord(**{**fields, **changes})


def make_actuator(ts: datetime = T0, level: int = 100, **changes: Any) -> ActuatorRecord:
    fields: dict[str, Any] = {
        "device_id": CPP,
        "actuator_id": "fan_main",
        "level": level,
        "owner": None,
        "ts": ts,
        "received_at": ts,
    }
    return ActuatorRecord(**{**fields, **changes})


def make_device(seen: datetime = T0, status: str = "online", **changes: Any) -> DeviceRecord:
    fields: dict[str, Any] = {
        "device_id": CPP,
        "status": status,
        "boot_id": "0000000a",
        "mode": "auto",
        "fw_version": "test",
        "channels": [{"channel": "temp_air", "unit": "degC", "period_ms": 2000}],
        "actuators": [],
        "last_state_at": seen,
        "last_seen_at": seen,
    }
    return DeviceRecord(**{**fields, **changes})


def make_skew(detected_at: datetime = T0, device_id: str = CPP) -> ClockSkewRecord:
    return ClockSkewRecord(
        device_id=device_id,
        kind="telemetry",
        ts=detected_at - timedelta(minutes=10),
        received_at=detected_at,
        skew_ms=-600_000,
        detected_at=detected_at,
    )


def make_request(
    created_at: datetime = T0, request_id: str = "r1", **changes: Any
) -> RequestRecord:
    record = RequestRecord(
        request_id=request_id,
        origin="manual",
        kind="manual",
        target=CPP,
        op="set_actuator",
        args={"id": "fan_main", "level": 300},
        lease_s=20,
        created_at=created_at,
        created_by="user:io",
    )
    return replace(record, **changes)


def make_hold(started_at: datetime = T0) -> dict[str, Any]:
    """holds に入れる値（OperationStore.add_hold の引数を DB の形にしたもの）。"""
    return {
        "target": CPP,
        "actuator_id": "pump",
        "level": 500,
        "lease_s": 60,
        "started_at": to_ms(started_at),
        "until": to_ms(started_at + timedelta(minutes=15)),
        "created_by": "user:io",
    }


def pulse(at_: str = "12:01", days: tuple[Day, ...] = DAYS, **changes: Any) -> Definition:
    """mcu-cpp-01 の pump を20秒動かす。既定は T0（土曜 12:00 JST）の1分後。"""
    action = Action(CPP, "pump", 1000, 20)
    definition = Definition("給水", True, "pulse", Trigger(days, time.fromisoformat(at_)), action)
    return replace(definition, **changes)


def window(
    start: str = "12:01", end: str = "12:03", days: tuple[Day, ...] = DAYS, **changes: Any
) -> Definition:
    trigger = Trigger(days, time.fromisoformat(start), time.fromisoformat(end))
    definition = Definition("照明", True, "window", trigger, Action(CPP, "led_grow", 700))
    return replace(definition, **changes)


WET = Condition(CPP, "soil", ">=", 60)
