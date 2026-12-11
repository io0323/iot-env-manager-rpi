"""BootRecord：印の消費、OS の boot_id の記録、壊れたファイル、OS の boot_id が取れないとき。"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from envmgr.adapters.system.boot_record import BootRecord, read_os_boot_id
from envmgr.domain.boot import BootDecision


def record(state_dir: Path, os_boot_id: str | None) -> BootRecord:
    return BootRecord(state_dir, lambda: os_boot_id)


def test_first_boot_writes_os_boot_id(tmp_path: Path) -> None:
    rec = record(tmp_path, "boot-A")
    evidence = rec.consume()
    assert evidence.decide() == BootDecision("power_on", "first_boot")
    assert rec.os_boot_id_path.read_text() == "boot-A\n"


def test_clean_shutdown_then_restart_is_software_and_marker_is_consumed(tmp_path: Path) -> None:
    record(tmp_path, "boot-A").consume()
    rec = record(tmp_path, "boot-A")
    assert rec.mark_clean_shutdown()
    assert rec.marker_path.read_text() == "clean\n"

    assert rec.consume().decide() == BootDecision("software", "clean_shutdown_marker")
    assert not rec.marker_path.exists()  # 読んだら消す
    # 次に異常で止まると、前の印で software と誤らない
    assert record(tmp_path, "boot-A").consume().decide() == BootDecision("watchdog", "same_os_boot")


def test_crash_on_new_os_boot_is_power_on(tmp_path: Path) -> None:
    record(tmp_path, "boot-A").consume()
    rec = record(tmp_path, "boot-B")
    assert rec.consume().decide() == BootDecision("power_on", "new_os_boot")
    assert rec.os_boot_id_path.read_text() == "boot-B\n"


def test_os_boot_id_unavailable(tmp_path: Path) -> None:
    """OS の boot_id が取れない：前回と違うとみなし、前回の記録は書き換えない。"""
    record(tmp_path, "boot-A").consume()
    rec = record(tmp_path, None)
    assert rec.consume().decide() == BootDecision("power_on", "new_os_boot")
    assert rec.os_boot_id_path.read_text() == "boot-A\n"


@pytest.mark.parametrize("content", [b"", b"   \n", b"\xff\xfe\x00", b"x" * 300])
def test_corrupt_os_boot_id_is_power_on(
    tmp_path: Path, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "os-boot-id").write_bytes(content)
    rec = record(tmp_path, "boot-A")
    with caplog.at_level(logging.WARNING):
        decision = rec.consume().decide()
    assert decision.reset_reason == "power_on"
    assert any("壊れている" in r.message or "読めない" in r.message for r in caplog.records)
    assert rec.os_boot_id_path.read_text() == "boot-A\n"  # いまの値で書き直す


def test_corrupt_marker_is_power_on_even_on_same_os_boot(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    record(tmp_path, "boot-A").consume()
    (tmp_path / "clean-shutdown").write_text("garbage")
    rec = record(tmp_path, "boot-A")
    with caplog.at_level(logging.WARNING):
        decision = rec.consume().decide()
    assert decision.reset_reason == "power_on"
    assert not rec.marker_path.exists()
    assert any("正常停止の印が壊れている" in r.message for r in caplog.records)


def test_unreadable_marker_is_power_on(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """印の場所がディレクトリ（読めない・消せない）でも起動は止めない。"""
    record(tmp_path, "boot-A").consume()
    (tmp_path / "clean-shutdown").mkdir()
    with caplog.at_level(logging.WARNING):
        decision = record(tmp_path, "boot-A").consume().decide()
    assert decision.reset_reason == "power_on"


def test_unwritable_state_dir_does_not_raise(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    rec = BootRecord(blocker / "state", lambda: "boot-A")
    with caplog.at_level(logging.WARNING):
        assert rec.consume().decide() == BootDecision("power_on", "first_boot")
        assert rec.mark_clean_shutdown() is False
    assert any("書けない" in r.message for r in caplog.records)


def test_read_os_boot_id_on_this_platform() -> None:
    """Linux・macOS では OS の boot_id（の文字列）が取れ、同じ起動のあいだは変わらない。"""
    first = read_os_boot_id()
    assert first
    assert read_os_boot_id() == first
