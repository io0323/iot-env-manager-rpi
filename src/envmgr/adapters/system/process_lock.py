"""二重起動の防止（詳細設計 第3章）。

状態ディレクトリのロックファイルに `fcntl.flock(LOCK_EX | LOCK_NB)` を掛ける。
プロセスが終われば（異常終了でも）OS がロックを外す。
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
from types import TracebackType

from envmgr.constants import LOCK_FILE_NAME

__all__ = ["LockHeldError", "ProcessLock"]


class LockHeldError(RuntimeError):
    """別のプロセスがロックを持っている。"""


class ProcessLock:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / LOCK_FILE_NAME
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        """ロックを取る。取れなければ LockHeldError。"""
        if self._fd is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            raise LockHeldError(
                f"別の app04 が動いている（{self.path} のロックを取れない）"
            ) from exc
        except OSError:
            os.close(fd)
            raise
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> ProcessLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
