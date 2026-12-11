"""起動要因（reset_reason）の判定（詳細設計 第3章、D2）。

正常停止の印と OS の boot_id から決める。判定の根拠を platform_reason に入れる。
入出力を持たない純粋な関数で、ファイルの読み書きは adapters/system/boot_record.py が行う。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

ResetReason = Literal["software", "power_on", "watchdog"]

PLATFORM_CLEAN_SHUTDOWN: Final = "clean_shutdown_marker"
PLATFORM_FIRST_BOOT: Final = "first_boot"
PLATFORM_NEW_OS_BOOT: Final = "new_os_boot"
PLATFORM_SAME_OS_BOOT: Final = "same_os_boot"


@dataclass(frozen=True)
class BootDecision:
    reset_reason: ResetReason
    platform_reason: str


def decide_reset_reason(
    marker_present: bool, prev_os_boot_id: str | None, cur_os_boot_id: str | None
) -> BootDecision:
    """第3章の表のとおりに決める（上から順に当てはめる）。

    | 前回の印 | OS の boot_id    | reset_reason | platform_reason       |
    | ある     | どれでも         | software     | clean_shutdown_marker |
    | ない     | 前回の記録がない | power_on     | first_boot            |
    | ない     | 前回と違う       | power_on     | new_os_boot           |
    | ない     | 前回と同じ       | watchdog     | same_os_boot          |

    いまの OS の boot_id が取れない（None）ときは「前回と違う」とみなす。
    """
    if marker_present:
        return BootDecision("software", PLATFORM_CLEAN_SHUTDOWN)
    if prev_os_boot_id is None:
        return BootDecision("power_on", PLATFORM_FIRST_BOOT)
    if cur_os_boot_id is None or cur_os_boot_id != prev_os_boot_id:
        return BootDecision("power_on", PLATFORM_NEW_OS_BOOT)
    return BootDecision("watchdog", PLATFORM_SAME_OS_BOOT)
