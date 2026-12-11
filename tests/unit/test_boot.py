"""decide_reset_reason（詳細設計 第3章の表）。"""

from __future__ import annotations

import pytest

from envmgr.domain.boot import BootDecision, decide_reset_reason


@pytest.mark.parametrize(
    ("marker", "prev", "cur", "expected"),
    [
        # 印がある → どれでも software
        (True, None, None, BootDecision("software", "clean_shutdown_marker")),
        (True, "A", "A", BootDecision("software", "clean_shutdown_marker")),
        (True, "A", "B", BootDecision("software", "clean_shutdown_marker")),
        # 印がない・前回の記録がない → power_on（first_boot）
        (False, None, "A", BootDecision("power_on", "first_boot")),
        (False, None, None, BootDecision("power_on", "first_boot")),
        # 印がない・前回と違う → power_on（new_os_boot）
        (False, "A", "B", BootDecision("power_on", "new_os_boot")),
        # 印がない・前回と同じ → watchdog（same_os_boot）
        (False, "A", "A", BootDecision("watchdog", "same_os_boot")),
    ],
)
def test_table(marker: bool, prev: str | None, cur: str | None, expected: BootDecision) -> None:
    assert decide_reset_reason(marker, prev, cur) == expected


def test_current_os_boot_id_unavailable_counts_as_different() -> None:
    """いまの OS の boot_id が取れないときは「前回と違う」とみなす。"""
    assert decide_reset_reason(False, "A", None) == BootDecision("power_on", "new_os_boot")
