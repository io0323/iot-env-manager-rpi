"""出力の一覧。範囲は state、現在の出力は telemetry、保持は HoldManager から。"""

from __future__ import annotations

from dataclasses import dataclass

from envmgr.services.holds import HoldManager
from envmgr.services.records import HoldRecord, RequestRecord
from envmgr.services.registry import ActuatorOutput, ActuatorSpec, DeviceRegistry, DeviceStatus

__all__ = ["Output", "list_outputs"]


@dataclass(frozen=True)
class Output:
    device_id: str
    actuator_id: str
    device_status: DeviceStatus
    spec: ActuatorSpec | None
    """state の actuators[]。telemetry にだけ出てくる出力なら None。"""
    current: ActuatorOutput | None
    """telemetry の出力。まだ受けていなければ None。"""
    hold: HoldRecord | None
    hold_limited: RequestRecord | None
    """保持の最後の done が安全制約で丸められていれば、その要求。"""


def list_outputs(registry: DeviceRegistry, holds: HoldManager) -> list[Output]:
    found = []
    for device_id in registry.device_ids():
        device = registry.get(device_id)
        assert device is not None
        for actuator_id in sorted({*device.actuator_specs, *device.actuators}):
            hold = holds.active_for(device_id, actuator_id)
            found.append(
                Output(
                    device_id,
                    actuator_id,
                    registry.status(device_id),
                    device.actuator_specs.get(actuator_id),
                    device.actuators.get(actuator_id),
                    hold,
                    None if hold is None else holds.limited(hold.id),
                )
            )
    return found
