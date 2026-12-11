"""DeviceRegistry の status（詳細設計 第4章「機器の状態」）と state の取り込み。"""

from __future__ import annotations

import pytest
from iotspec.clock import VirtualClock
from iotspec.envelope import Envelope
from iotspec.profile import PROFILE_DIR

from envmgr.adapters.profiles import ProfileStore
from envmgr.services.registry import DeviceRegistry
from tests.helpers import builder, state_payload, virtual_clock


@pytest.fixture
def clock() -> VirtualClock:
    return virtual_clock()


@pytest.fixture
def registry() -> DeviceRegistry:
    return DeviceRegistry(ProfileStore(PROFILE_DIR))


def state(
    clock: VirtualClock, device_id: str, status: str, bridged_by: str | None = None
) -> Envelope:
    return builder(device_id, clock).build("state", state_payload(status, bridged_by=bridged_by))


def test_never_received_state_is_unknown(registry: DeviceRegistry) -> None:
    assert registry.status("mcu-cpp-01") == "unknown"


def test_online_and_offline(registry: DeviceRegistry, clock: VirtualClock) -> None:
    registry.apply_state(state(clock, "mcu-cpp-01", "online"), clock.now())
    assert registry.status("mcu-cpp-01") == "online"
    registry.apply_state(state(clock, "mcu-cpp-01", "offline"), clock.now())
    assert registry.status("mcu-cpp-01") == "offline"


def test_bridged_device_follows_its_gateway(registry: DeviceRegistry, clock: VirtualClock) -> None:
    registry.apply_state(state(clock, "mcu-c-01", "online", bridged_by="gw-01"), clock.now())
    # gw-01 の state を受けていない → 配下は不明
    assert registry.status("mcu-c-01") == "unknown"
    registry.apply_state(state(clock, "gw-01", "online"), clock.now())
    assert registry.status("mcu-c-01") == "online"
    # gw-01 が offline → 配下は不明（offline ではない）
    registry.apply_state(state(clock, "gw-01", "offline"), clock.now())
    assert registry.status("gw-01") == "offline"
    assert registry.status("mcu-c-01") == "unknown"


def test_bridged_device_reported_offline_is_offline(
    registry: DeviceRegistry, clock: VirtualClock
) -> None:
    """作品03が代わりに出した offline の state（bridged_by 付き）は offline。"""
    registry.apply_state(state(clock, "gw-01", "online"), clock.now())
    registry.apply_state(state(clock, "mcu-c-01", "offline", bridged_by="gw-01"), clock.now())
    assert registry.status("mcu-c-01") == "offline"


def test_bridge_cycle_is_unknown(registry: DeviceRegistry, clock: VirtualClock) -> None:
    registry.apply_state(state(clock, "aa-01", "online", bridged_by="bb-01"), clock.now())
    registry.apply_state(state(clock, "bb-01", "online", bridged_by="aa-01"), clock.now())
    assert registry.status("aa-01") == "unknown"


def test_state_fields_are_kept(registry: DeviceRegistry, clock: VirtualClock) -> None:
    payload = state_payload(
        channels=[{"channel": "temp_air", "unit": "degC", "period_ms": 1500}],
        actuators=[{"id": "pump", "min": 0, "max": 1000, "max_on_s": 600}],
        mode="manual",
    )
    envelope = builder("mcu-cpp-01", clock, "deadbeef").build("state", payload)
    registry.apply_state(envelope, clock.now())
    record = registry.get("mcu-cpp-01")
    assert record is not None
    assert record.boot_id == "deadbeef"
    assert record.mode == "manual"
    assert record.actuator_specs["pump"].max_on_s == 600
    assert registry.period_ms("mcu-cpp-01", "temp_air") == 1500  # state を優先
    assert registry.device_ids() == ["mcu-cpp-01"]


def test_period_from_profile_until_state(registry: DeviceRegistry) -> None:
    store = ProfileStore(PROFILE_DIR)
    assert registry.period_ms("mcu-cpp-01", "humidity") == store.period_ms("mcu-cpp-01", "humidity")
    assert registry.period_ms("mcu-cpp-01", "no_such_channel") is None
