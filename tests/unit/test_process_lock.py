"""プロセスロック：2つ目の起動は終了コード 1 で止まる（詳細設計 第3章）。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from envmgr.adapters.system.process_lock import LockHeldError, ProcessLock
from envmgr.constants import EXIT_CONFIG_ERROR, EXIT_LOCKED
from tests.helpers import SESSION_SECRET


def test_second_lock_in_same_process_fails(tmp_path: Path) -> None:
    with ProcessLock(tmp_path) as first:
        assert first.held
        assert (tmp_path / "app04.lock").read_text() == f"{os.getpid()}\n"
        with pytest.raises(LockHeldError, match="別の app04 が動いている"):
            ProcessLock(tmp_path).acquire()
    # 外したら取れる
    with ProcessLock(tmp_path) as again:
        assert again.held
    assert not again.held


def _run_app04(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "envmgr.cli", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _env(state_dir: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("APP04_")}
    env.pop("CREDENTIALS_DIRECTORY", None)
    env.update({"APP04_MQTT_PASSWORD": "x", "APP04_STATE_DIR": str(state_dir)})
    env["APP04_SESSION_SECRET"] = SESSION_SECRET
    env["APP04_DB_PATH"] = str(state_dir / "app04.db")
    return env


def test_second_app04_exits_with_1(tmp_path: Path) -> None:
    with ProcessLock(tmp_path):
        result = _run_app04("serve", "--port", "0", env=_env(tmp_path))
    assert result.returncode == EXIT_LOCKED
    assert "別の app04 が動いている" in result.stderr


def test_config_error_exits_with_2(tmp_path: Path) -> None:
    env = _env(tmp_path)
    env["APP04_SITE"] = "Not Valid"
    result = _run_app04("serve", env=env)
    assert result.returncode == EXIT_CONFIG_ERROR
    assert "APP04_SITE" in result.stderr
    result = _run_app04("--contract-scenario", env=env)
    assert result.returncode == EXIT_CONFIG_ERROR


def test_no_command_prints_help(tmp_path: Path) -> None:
    result = _run_app04(env=_env(tmp_path))
    assert result.returncode == EXIT_CONFIG_ERROR
    assert "serve" in result.stdout
