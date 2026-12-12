"""`app04 --contract-scenario`：契約テスト用の動き（詳細設計 第11章）。

対象のチェックは `iotspec-contract --role app-01`。

通常の起動と同じ順序（state(online) → BOOT）で接続し、下の表の操作を接続からの時刻で行う。
SIGTERM・SIGINT を受けるまで動き続け、受けたら通常の停止（state(offline) → 切断）をする。

P1・P2 は 0秒の行（接続と BOOT）だけ。request の行は P3（手動・保持）と P4（スケジュール）で足す。
状態ディレクトリと DB は一時ディレクトリに作り、`app04 serve` の記録・ロック・DB に触れない。
"""

from __future__ import annotations

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from envmgr.lifecycle import Container

__all__ = ["IMPLEMENTED_PHASE", "STEPS", "ScenarioStep", "run_contract_scenario"]

logger = logging.getLogger(__name__)

IMPLEMENTED_PHASE = 2
"""この版で実装済みのフェーズ。これより後のフェーズの行は飛ばす。"""

Action = Callable[[Container], Awaitable[None]]


@dataclass(frozen=True)
class ScenarioStep:
    at_s: float
    """接続からの秒数。"""
    description: str
    checks: tuple[str, ...]
    phase: int
    """実装するフェーズ。"""
    action: Action | None = None
    """None の行は MqttLink の起動が兼ねる（0秒）か、未実装。"""


STEPS: tuple[ScenarioStep, ...] = (
    ScenarioStep(0, "state(online) → BOOT", ("boot_after_online",), 1),
    ScenarioStep(
        1,
        "手動 request A（mcu-cpp-01、fan_main 300、lease_s 9）",
        ("request_schema", "retransmission"),
        3,
    ),
    ScenarioStep(
        2, "手動 request B（led_grow 400、lease_s 9）", ("request_schema", "ack_tracking"), 3
    ),
    ScenarioStep(
        3,
        "スケジュールの発火（pulse、schedule_id 1、planned_at = 3秒の時刻）",
        ("schedule_request_id",),
        4,
    ),
    ScenarioStep(
        4, "保持（pump、lease_s 9、3秒ごとに新しい request_id。19秒まで）", ("lease_renewal",), 3
    ),
)


async def run_contract_scenario(container: Container, stop: asyncio.Event | None = None) -> None:
    """接続して表の操作を行い、stop（既定は SIGTERM・SIGINT）まで動き続ける。"""
    stop = stop if stop is not None else asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await container.start()
        for step in STEPS:
            if step.phase > IMPLEMENTED_PHASE:
                logger.info(
                    "契約シナリオ %gs: %s（P%d で実装）", step.at_s, step.description, step.phase
                )
                continue
            if step.action is not None:
                await step.action(container)
        await stop.wait()
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
        await container.stop()
