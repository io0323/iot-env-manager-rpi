"""`app04 --contract-scenario`：契約テスト用の動き（詳細設計 第11章）。

対象のチェックは `iotspec-contract --role app-01`。

通常の起動と同じ順序（state(online) → BOOT）で接続し、下の表の操作を接続からの時刻で行う。
SIGTERM・SIGINT を受けるまで動き続け、受けたら通常の停止（state(offline) → 切断）をする。

手動の request・スケジュール・保持は、本番と同じ RequestTracker・ScheduleLoop・HoldManager を通す。
保持の lease_s だけは
観測の時間に収めるため 9秒にする（`build_container(hold_lease_s=9)`）。
状態ディレクトリと DB は一時ディレクトリに作り、`app04 serve` の記録・ロック・DB に触れない。
"""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from iotspec.constants import DEVICE_MCU_CPP_01

from envmgr.adapters.mqtt.link import MqttLink
from envmgr.constants import CONTRACT_LEASE_S
from envmgr.domain.schedules import DAYS, Action, Definition, Trigger
from envmgr.lifecycle import Container
from envmgr.services.requests import Command

__all__ = ["STEPS", "ScenarioStep", "run_contract_scenario"]

logger = logging.getLogger(__name__)

StepAction = Callable[[Container, datetime], Awaitable[None]]
"""引数は、表の時刻（接続からの時刻で計算したもの）。"""


@dataclass(frozen=True)
class ScenarioStep:
    at_s: float
    """接続からの秒数。"""
    description: str
    checks: tuple[str, ...]
    action: StepAction | None = None
    """None の行（0秒）は MqttLink の起動が兼ねる。"""


CREATED_BY = "contract-scenario"
TARGET = DEVICE_MCU_CPP_01
HOLD_FOR = timedelta(seconds=15)
"""保持は 4〜19秒。"""


def _manual(actuator_id: str, level: int) -> StepAction:
    async def send(container: Container, _: datetime) -> None:
        args = {"id": actuator_id, "level": level}
        await container.tracker.submit(
            Command(TARGET, "set_actuator", args, CONTRACT_LEASE_S),
            origin="manual",
            created_by=CREATED_BY,
        )

    return send


async def _schedule(container: Container, due: datetime) -> None:
    """一時 DB に pulse を1件登録し（schedule_id 1）、表の時刻を予定時刻として発火する。

    登録した曜日・時刻からは観測の間に発火しないよう、前の日の曜日にしておく。
    """
    planned_at = due.replace(microsecond=due.microsecond // 1000 * 1000)
    yesterday = DAYS[(due.astimezone(container.settings.tzinfo).weekday() - 1) % len(DAYS)]
    record = await container.schedules.create(
        Definition(
            name=CREATED_BY,
            enabled=True,
            mode="pulse",
            trigger=Trigger((yesterday,), time(0)),
            action=Action(TARGET, "buzzer", 1000, CONTRACT_LEASE_S),
        )
    )
    await container.schedules.fire(record.id, planned_at)


async def _hold(container: Container, _: datetime) -> None:
    await container.holds.start_hold(
        target=TARGET,
        actuator_id="pump",
        level=1000,
        until=container.clock.now() + HOLD_FOR,
        created_by=CREATED_BY,
    )


STEPS: tuple[ScenarioStep, ...] = (
    ScenarioStep(0, "state(online) → BOOT", ("boot_after_online",)),
    ScenarioStep(
        1,
        "手動 request A（mcu-cpp-01、fan_main 300、lease_s 9）",
        ("request_schema", "retransmission"),
        _manual("fan_main", 300),
    ),
    ScenarioStep(
        2,
        "手動 request B（led_grow 400、lease_s 9）",
        ("request_schema", "ack_tracking"),
        _manual("led_grow", 400),
    ),
    ScenarioStep(
        3,
        "スケジュールの発火（pulse、schedule_id 1、planned_at = 3秒の時刻）",
        ("schedule_request_id",),
        _schedule,
    ),
    ScenarioStep(
        4,
        "保持（pump、lease_s 9、3秒ごとに新しい request_id。19秒まで）",
        ("lease_renewal",),
        _hold,
    ),
)


async def _run_steps(container: Container) -> None:
    """接続（購読まで）を待ち、そこからの時刻で表の操作を行う。"""
    if isinstance(container.link, MqttLink):
        await container.link.wait_ready()
    started = container.clock.now()
    for step in STEPS:
        if step.action is None:
            continue
        due = started + timedelta(seconds=step.at_s)
        await asyncio.sleep(max(0.0, (due - container.clock.now()).total_seconds()))
        logger.info("契約シナリオ %gs: %s", step.at_s, step.description)
        await step.action(container, due)


async def run_contract_scenario(container: Container, stop: asyncio.Event | None = None) -> None:
    """接続して表の操作を行い、stop（既定は SIGTERM・SIGINT）まで動き続ける。"""
    stop = stop if stop is not None else asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await container.start()
        steps = asyncio.create_task(_run_steps(container))
        steps.add_done_callback(_log_failure)
        await stop.wait()
        steps.cancel()
        await asyncio.gather(steps, return_exceptions=True)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
        await container.stop()


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.error("契約シナリオの操作に失敗した", exc_info=exc)
