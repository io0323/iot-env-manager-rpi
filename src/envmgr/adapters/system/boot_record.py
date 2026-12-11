"""正常停止の印と OS の boot_id の読み書き（詳細設計 第3章、D2）。

- `clean-shutdown`：正常停止の最後に書く。起動時に有無を読んだら消す（次に異常で止まったとき、
  前の印で software と誤らないため）
- `os-boot-id`：起動時に、書き換える前に前回の値を読み、いまの OS の boot_id を書く
- 書いたら fsync する（一時ファイル → fsync → rename → ディレクトリを fsync）
- ファイルが壊れていても起動は止めず、warning をログに出して power_on とする
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from envmgr.constants import (
    CLEAN_SHUTDOWN_MARKER_CONTENT,
    CLEAN_SHUTDOWN_MARKER_NAME,
    LINUX_OS_BOOT_ID_PATH,
    MACOS_OS_BOOT_ID_COMMAND,
    OS_BOOT_ID_COMMAND_TIMEOUT_S,
    OS_BOOT_ID_FILE_NAME,
    OS_BOOT_ID_MAX_LENGTH,
)
from envmgr.domain.boot import BootDecision, decide_reset_reason

__all__ = ["BootEvidence", "BootRecord", "OsBootIdReader", "read_os_boot_id"]

logger = logging.getLogger(__name__)

OsBootIdReader = Callable[[], str | None]
"""いまの OS の boot_id を返す。取れなければ None。テストでは固定値を返す関数を渡す。"""


def _clean_line(text: str) -> str | None:
    line = text.strip()
    if not line or len(line) > OS_BOOT_ID_MAX_LENGTH or "\n" in line:
        return None
    return line


def read_os_boot_id() -> str | None:
    """Linux は /proc/sys/kernel/random/boot_id、macOS は `sysctl -n kern.boottime` の文字列。"""
    try:
        if sys.platform == "darwin":
            result = subprocess.run(
                MACOS_OS_BOOT_ID_COMMAND,
                capture_output=True,
                text=True,
                check=True,
                timeout=OS_BOOT_ID_COMMAND_TIMEOUT_S,
            )
            return _clean_line(result.stdout)
        return _clean_line(Path(LINUX_OS_BOOT_ID_PATH).read_text(encoding="utf-8"))
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as exc:
        logger.warning("OS の boot_id を取れない（前回と違うとみなす）: %s", exc)
        return None


@dataclass(frozen=True)
class BootEvidence:
    """起動時に読んだ記録。corrupt なら印・前回の値は使わない（power_on にする）。"""

    marker_present: bool
    prev_os_boot_id: str | None
    cur_os_boot_id: str | None
    corrupt: bool = False

    def decide(self) -> BootDecision:
        if self.corrupt:
            return decide_reset_reason(False, None, self.cur_os_boot_id)
        return decide_reset_reason(self.marker_present, self.prev_os_boot_id, self.cur_os_boot_id)


class BootRecord:
    def __init__(self, state_dir: Path, os_boot_id: OsBootIdReader = read_os_boot_id) -> None:
        self.state_dir = state_dir
        self._os_boot_id = os_boot_id

    @property
    def marker_path(self) -> Path:
        return self.state_dir / CLEAN_SHUTDOWN_MARKER_NAME

    @property
    def os_boot_id_path(self) -> Path:
        return self.state_dir / OS_BOOT_ID_FILE_NAME

    # ------------------------------------------------------------ 起動時

    def consume(self) -> BootEvidence:
        """印と前回の OS の boot_id を読み、印を消し、いまの OS の boot_id を書く。"""
        corrupt = False
        marker_present = False
        marker = self.marker_path
        if marker.exists() or marker.is_symlink():
            try:
                content = marker.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning("正常停止の印を読めない（power_on とする）: %s: %s", marker, exc)
                corrupt = True
            else:
                if content == CLEAN_SHUTDOWN_MARKER_CONTENT:
                    marker_present = True
                else:
                    logger.warning("正常停止の印が壊れている（power_on とする）: %s", marker)
                    corrupt = True
            self._remove(marker)

        prev: str | None = None
        path = self.os_boot_id_path
        if path.exists() or path.is_symlink():
            try:
                prev = _clean_line(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                logger.warning(
                    "前回の OS の boot_id を読めない（power_on とする）: %s: %s", path, exc
                )
                corrupt = True
            else:
                if prev is None:
                    logger.warning("前回の OS の boot_id が壊れている（power_on とする）: %s", path)
                    corrupt = True

        cur = self._os_boot_id()
        if cur is not None:
            self._write_durably(path, cur + "\n")
        return BootEvidence(marker_present, None if corrupt else prev, cur, corrupt)

    # ------------------------------------------------------------ 停止時

    def mark_clean_shutdown(self) -> bool:
        """正常停止の印を書いて fsync する。書けなければ warning を出して False。"""
        return self._write_durably(self.marker_path, CLEAN_SHUTDOWN_MARKER_CONTENT)

    # ------------------------------------------------------------ ファイル操作

    def _remove(self, path: Path) -> None:
        try:
            path.unlink()
        except OSError as exc:
            logger.warning("消せない: %s: %s", path, exc)
            return
        self._sync_dir()

    def _write_durably(self, path: Path, content: str) -> bool:
        tmp = path.with_name(path.name + ".tmp")
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, content.encode("utf-8"))
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("書けない: %s: %s", path, exc)
            with contextlib.suppress(OSError):
                tmp.unlink()
            return False
        self._sync_dir()
        return True

    def _sync_dir(self) -> None:
        try:
            fd = os.open(self.state_dir, os.O_RDONLY)
        except OSError as exc:
            logger.warning("ディレクトリを開けない: %s: %s", self.state_dir, exc)
            return
        try:
            os.fsync(fd)
        except OSError as exc:
            logger.warning("ディレクトリを fsync できない: %s: %s", self.state_dir, exc)
        finally:
            os.close(fd)
