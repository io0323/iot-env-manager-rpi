"""コマンド `app04`（詳細設計 第10章）：DB の移行、トークン、過去データ、終了コード。"""

from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import argon2
import pytest

from envmgr.cli import main
from envmgr.constants import EXIT_CONFIG_ERROR, EXIT_OK
from envmgr.domain.access import hash_token
from tests.helpers import SESSION_SECRET


@pytest.fixture
def new_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "var" / "app04.db"
    monkeypatch.setenv("APP04_DB_PATH", str(path))
    return path


def test_db_upgrade_then_token_create(new_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """MQTT のパスワードがなくても動く。平文は一度だけ出し、DB にはハッシュだけを置く。"""
    create = ["token", "create", "--role", "operator", "--name", " ci "]
    assert main(create) == EXIT_CONFIG_ERROR  # 移行の前
    assert "app04 db upgrade" in capsys.readouterr().err
    assert not new_db.exists()

    assert main(["db", "upgrade"]) == EXIT_OK
    capsys.readouterr()
    assert main(create) == EXIT_OK
    token = capsys.readouterr().out.strip()
    assert token.startswith("app04_")
    with sqlite3.connect(new_db) as conn:
        rows = conn.execute("SELECT name, role, token_hash FROM api_tokens").fetchall()
    assert rows == [("ci", "operator", hash_token(token))]


def test_db_check(new_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """systemd の ExecStartPre：DB を作らず、移行が最新でなければ終了コード 2。"""
    assert main(["db", "check"]) == EXIT_CONFIG_ERROR
    assert "いま なし" in capsys.readouterr().err and not new_db.exists()
    assert main(["db", "upgrade"]) == EXIT_OK
    capsys.readouterr()
    assert main(["db", "check"]) == EXIT_OK
    assert "まで適用済み" in capsys.readouterr().out


def test_user_create(
    new_db: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """パスワードは標準入力の1行目から読み、DB には Argon2id のハッシュだけを置く。"""

    def create(name: str, stdin: str) -> int:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        return main(["user", "create", "--role", "admin", "--name", name])

    assert main(["db", "upgrade"]) == EXIT_OK
    assert create("io", "ひみつ pass\n2行目\n") == EXIT_OK
    with sqlite3.connect(new_db) as conn:
        ((name, role, hashed),) = conn.execute("SELECT name, role, password_hash FROM users")
    assert (name, role) == ("io", "admin")
    assert hashed.startswith("$argon2id$")
    assert argon2.PasswordHasher().verify(hashed, "ひみつ pass")
    assert "ひみつ" not in "".join(capsys.readouterr())

    assert create("io", "other\n") == EXIT_CONFIG_ERROR
    assert "もういる" in capsys.readouterr().err
    assert create("empty", "\n") == EXIT_CONFIG_ERROR
    assert "空にできない" in capsys.readouterr().err


def test_serve_refuses_a_pending_migration(
    new_db: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("APP04_MQTT_PASSWORD", "x")
    monkeypatch.setenv("APP04_SESSION_SECRET", SESSION_SECRET)
    monkeypatch.setenv("APP04_STATE_DIR", str(tmp_path / "state"))
    assert main(["serve"]) == EXIT_CONFIG_ERROR
    assert "app04 db upgrade" in caplog.text
    assert not new_db.exists()


def test_seed_history_command(new_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["db", "upgrade"]) == EXIT_OK
    assert main(["seed-history", "--days", "1", "--seed", "3"]) == EXIT_OK
    out = capsys.readouterr().out
    assert "readings_raw: " in out and "readings_1h: " in out


def test_report_command(
    new_db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """手で作る。もう一度作っても行は増えない。作る時刻の前の期間は断る。"""
    data_dir = new_db.parent / "data"
    monkeypatch.setenv("APP04_DATA_DIR", str(data_dir))
    assert main(["db", "upgrade"]) == EXIT_OK
    command = ["report", "--kind", "weekly", "--date", "2026-01-07"]
    for _ in range(2):
        capsys.readouterr()
        assert main(command) == EXIT_OK
        path = Path(capsys.readouterr().out.strip())
        assert path == data_dir / "reports/2026/weekly-2026-01-05.html" and path.is_file()
    with sqlite3.connect(new_db) as conn:
        assert conn.execute("SELECT kind, path FROM reports").fetchall() == [
            ("weekly", "reports/2026/weekly-2026-01-05.html")
        ]
    assert main([*command[:-1], "2999-01-01"]) == EXIT_CONFIG_ERROR
    assert "2999-01-07 06:00 から作れる" in capsys.readouterr().err
    monkeypatch.setenv("APP04_THRESHOLDS_FILE", str(data_dir / "none.yaml"))
    assert main(command) == EXIT_CONFIG_ERROR


@pytest.mark.parametrize(
    "argv",
    [
        ["seed-history"],
        ["seed-history", "--days", "0"],
        ["seed-history", "--days", "731"],
        ["token", "create", "--role", "root", "--name", "x"],
        ["token", "create", "--role", "viewer", "--name", " "],
        ["user", "create", "--role", "root", "--name", "x"],
        ["user", "create", "--role", "viewer", "--name", "x" * 65],
        ["report", "--kind", "monthly", "--date", "2026-12-11"],
        ["report", "--kind", "daily", "--date", "12/11"],
        ["token"],
        ["db"],
    ],
)
def test_bad_arguments(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(argv)
    assert caught.value.code == 2
    assert "app04" in capsys.readouterr().err


def test_bad_storage_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("APP04_DB_PATH", str(tmp_path))
    monkeypatch.setenv("APP04_TIMEZONE", "Asia/Nowhere")
    assert main(["db", "upgrade"]) == EXIT_CONFIG_ERROR
    err = capsys.readouterr().err
    assert "APP04_DB_PATH" in err and "APP04_TIMEZONE" in err


def test_upgrade_reports_a_broken_db(new_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    new_db.parent.mkdir(parents=True)
    new_db.write_bytes(b"not a database" * 100)
    assert main(["db", "upgrade"]) == EXIT_CONFIG_ERROR
    assert "DB を開けない" in capsys.readouterr().err
