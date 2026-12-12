"""BootRecord：印の消費、OS の boot_id の記録、壊れたファイル、OS の boot_id が取れないとき。"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from envmgr.adapters.system.boot_record import BootRecord, read_os_boot_id
from envmgr.domain.boot import BootDecision, decide_reset_reason


def boot(state_dir: Path, os_boot_id: str | None) -> BootDecision:
    """1回の起動：証拠を集めて判定する。"""
    return decide_reset_reason(BootRecord(state_dir, lambda: os_boot_id).consume())


def test_first_boot_writes_os_boot_id(tmp_path: Path) -> None:
    assert boot(tmp_path, "boot-A") == BootDecision("power_on", "no_previous_record")
    assert (tmp_path / "os-boot-id").read_text() == "boot-A\n"


def test_clean_shutdown_is_software_and_marker_is_consumed(tmp_path: Path) -> None:
    boot(tmp_path, "boot-A")
    record = BootRecord(tmp_path, lambda: "boot-A")
    assert record.mark_clean_shutdown()
    assert record.marker_path.read_text() == "clean\n"
    assert boot(tmp_path, "boot-A") == BootDecision("software", "clean_shutdown_marker")
    assert not record.marker_path.exists()  # 読んだら消す
    # 次に異常で止まると、前の印で software と誤らない
    assert boot(tmp_path, "boot-A") == BootDecision("watchdog", "same_os_boot")


def test_crash_then_new_os_boot_is_power_on(tmp_path: Path) -> None:
    boot(tmp_path, "boot-A")
    assert boot(tmp_path, "boot-B") == BootDecision("power_on", "new_os_boot")
    assert (tmp_path / "os-boot-id").read_text() == "boot-B\n"


def test_os_boot_id_unavailable_is_unknown(tmp_path: Path) -> None:
    boot(tmp_path, "boot-A")
    assert boot(tmp_path, None) == BootDecision("unknown", "os_boot_id_unreadable")
    assert (tmp_path / "os-boot-id").read_text() == "boot-A\n"  # 前回の記録は書き換えない


@pytest.mark.parametrize("content", [b"", b"   \n", b"\xff\xfe\x00", b"x" * 300])
def test_corrupt_record_is_unknown(
    tmp_path: Path, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "os-boot-id").write_bytes(content)
    with caplog.at_level(logging.WARNING):
        assert boot(tmp_path, "boot-A") == BootDecision("unknown", "record_unreadable")
    assert any("記録を読めない" in r.message for r in caplog.records)
    assert (tmp_path / "os-boot-id").read_text() == "boot-A\n"  # いまの値で書き直す


def test_record_that_is_not_a_regular_file_is_unknown(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "os-boot-id").mkdir()
    with caplog.at_level(logging.WARNING):
        assert boot(tmp_path, "boot-A") == BootDecision("unknown", "record_unreadable")


def test_marker_is_judged_by_existence(tmp_path: Path) -> None:
    """作品03 と同じく、印は中身でなく有無で決める。"""
    (tmp_path / "clean-shutdown").write_bytes(b"")
    assert boot(tmp_path, "boot-A") == BootDecision("software", "clean_shutdown_marker")


def test_unusable_state_dir_does_not_raise(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """印の有無も記録も読めない（パスの途中がファイル）。起動は止めない。"""
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    with caplog.at_level(logging.WARNING):
        assert boot(blocker / "state", "boot-A") == BootDecision("unknown", "record_unreadable")
        assert BootRecord(blocker / "state").mark_clean_shutdown() is False
    assert any("印の有無を読めない" in r.message for r in caplog.records)
    assert any("書けない" in r.message for r in caplog.records)


def test_read_os_boot_id_on_this_platform() -> None:
    """Linux・macOS では OS の boot_id が取れ、同じ起動のあいだは変わらない。"""
    first = read_os_boot_id()
    assert first
    assert read_os_boot_id() == first
