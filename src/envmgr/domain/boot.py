"""起動要因（reset_reason）の判定（詳細設計 第3章、D2、OQ-5）。

作品03 v0.9.6 の `ResetReason.h` と同じ値・同じ順番で決める。判定の根拠を platform_reason に入れる。
入出力を持たない純粋な関数で、証拠は adapters/system/boot_record.py が集める。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

ResetReason = Literal["software", "power_on", "watchdog", "unknown"]

PLATFORM_CLEAN_SHUTDOWN: Final = "clean_shutdown_marker"
PLATFORM_RECORD_UNREADABLE: Final = "record_unreadable"
PLATFORM_NO_PREVIOUS_RECORD: Final = "no_previous_record"
PLATFORM_OS_BOOT_ID_UNREADABLE: Final = "os_boot_id_unreadable"
PLATFORM_SAME_OS_BOOT: Final = "same_os_boot"
PLATFORM_NEW_OS_BOOT: Final = "new_os_boot"


@dataclass(frozen=True)
class ResetEvidence:
    """起動時に集めた証拠（作品03 の ResetEvidence と同じ意味）。"""

    marker_present: bool = False
    """前回の正常停止の印がある。"""
    record_unreadable: bool = False
    """印の有無、または前回の OS の boot_id の記録が読めない。"""
    previous_os_boot_id: str | None = None
    """前回の起動時に記録した OS の boot_id。None は記録がない（初回）。"""
    current_os_boot_id: str | None = None
    """いまの OS の boot_id。None は読めない。"""


@dataclass(frozen=True)
class BootDecision:
    reset_reason: ResetReason
    platform_reason: str


def decide_reset_reason(evidence: ResetEvidence) -> BootDecision:
    """第3章の表のとおりに、上から順に当てはめる。

    | 印   | 前回の OS の boot_id | いまの boot_id | reset_reason | platform_reason       |
    | ある | —                    | —              | software     | clean_shutdown_marker |
    | ない | 読めない             | —              | unknown      | record_unreadable     |
    | ない | 無い（初回）         | —              | power_on     | no_previous_record    |
    | ない | ある                 | 読めない       | unknown      | os_boot_id_unreadable |
    | ない | ある                 | 前回と同じ     | watchdog     | same_os_boot          |
    | ない | ある                 | 前回と違う     | power_on     | new_os_boot           |
    """
    if evidence.marker_present:
        return BootDecision("software", PLATFORM_CLEAN_SHUTDOWN)
    if evidence.record_unreadable:
        return BootDecision("unknown", PLATFORM_RECORD_UNREADABLE)
    if evidence.previous_os_boot_id is None:
        return BootDecision("power_on", PLATFORM_NO_PREVIOUS_RECORD)
    if evidence.current_os_boot_id is None:
        return BootDecision("unknown", PLATFORM_OS_BOOT_ID_UNREADABLE)
    if evidence.current_os_boot_id == evidence.previous_os_boot_id:
        return BootDecision("watchdog", PLATFORM_SAME_OS_BOOT)
    return BootDecision("power_on", PLATFORM_NEW_OS_BOOT)
