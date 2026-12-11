"""decide_reset_reason（詳細設計 第3章の6行の表、OQ-5）。"""

from __future__ import annotations

import pytest

from envmgr.domain.boot import BootDecision, ResetEvidence, decide_reset_reason


@pytest.mark.parametrize(
    ("evidence", "reset_reason", "platform_reason"),
    [
        (ResetEvidence(True, False, "A", "B"), "software", "clean_shutdown_marker"),
        (ResetEvidence(False, True, None, "A"), "unknown", "record_unreadable"),
        (ResetEvidence(False, False, None, "A"), "power_on", "no_previous_record"),
        (ResetEvidence(False, False, "A", None), "unknown", "os_boot_id_unreadable"),
        (ResetEvidence(False, False, "A", "A"), "watchdog", "same_os_boot"),
        (ResetEvidence(False, False, "A", "B"), "power_on", "new_os_boot"),
    ],
)
def test_table(evidence: ResetEvidence, reset_reason: str, platform_reason: str) -> None:
    decision = decide_reset_reason(evidence)
    assert (decision.reset_reason, decision.platform_reason) == (reset_reason, platform_reason)


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        # 印は、記録や OS の boot_id が読めなくても優先する
        (ResetEvidence(True, True, None, None), "clean_shutdown_marker"),
        # 記録が読めないことは、いまの OS の boot_id が読めないことより先に見る
        (ResetEvidence(False, True, "A", None), "record_unreadable"),
        # 初回は、いまの OS の boot_id が読めなくても power_on
        (ResetEvidence(False, False, None, None), "no_previous_record"),
    ],
)
def test_rows_apply_from_the_top(evidence: ResetEvidence, expected: str) -> None:
    assert decide_reset_reason(evidence).platform_reason == expected


def test_default_evidence_is_first_boot() -> None:
    assert decide_reset_reason(ResetEvidence()) == BootDecision("power_on", "no_previous_record")
