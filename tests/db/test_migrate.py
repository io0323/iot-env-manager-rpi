"""移行と接続時の PRAGMA（詳細設計 第5章）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db import migrate
from envmgr.adapters.db.engine import database_url
from envmgr.adapters.db.migrate import (
    MigrationError,
    check_migrated,
    current_revision,
    head_revision,
    upgrade,
)
from envmgr.adapters.db.models import Base

TABLES = {
    "readings_raw",
    "readings_1m",
    "readings_1h",
    "latest_readings",
    "latest_actuators",
    "devices",
    "events",
    "clock_skew_findings",
    "api_tokens",
    "requests",
    "holds",
    "schedules",
    "schedule_runs",
    "schedule_run_renewals",
    "users",
    "notifications",
    "reports",
}


def tables(path: Path) -> set[str]:
    """作品04 の表と alembic_version。SQLite が自分で作る表（sqlite_sequence）は除く。"""
    with sqlite3.connect(path) as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {name for name in names if not name.startswith("sqlite_")}


def test_upgrade_creates_every_table(tmp_path: Path) -> None:
    path = tmp_path / "var" / "app04.db"  # 親ディレクトリも作る
    assert upgrade(path) == head_revision() == check_migrated(path)
    assert tables(path) == TABLES | {"alembic_version"}
    assert upgrade(path) == head_revision()  # もう一度適用しても何も起きない


def test_migration_matches_the_models(db_path: Path) -> None:
    engine = create_engine(database_url(db_path, driver="pysqlite"))
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
    engine.dispose()


def test_auto_vacuum_is_set_before_the_first_table(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA auto_vacuum").fetchone() == (2,)  # INCREMENTAL


def test_downgrade_removes_every_table(tmp_path: Path) -> None:
    path = tmp_path / "app04.db"
    upgrade(path)
    engine = create_engine(database_url(path, driver="pysqlite"))
    config = migrate._config()
    with engine.connect() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "base")
        conn.commit()
    engine.dispose()
    assert tables(path) == {"alembic_version"}
    with pytest.raises(MigrationError, match="いま なし"):
        check_migrated(path)


def test_existing_requests_have_no_limits_after_the_upgrade(tmp_path: Path) -> None:
    """v0.9.0（0004）の DB を上げても要求は残り、limited・applied は NULL（分からない）。"""
    path = tmp_path / "app04.db"
    upgrade(path)
    engine = create_engine(database_url(path, driver="pysqlite"))
    config = migrate._config()
    with engine.connect() as conn:
        config.attributes["connection"] = conn
        command.downgrade(config, "0004")
        conn.commit()
        conn.execute(
            text(
                "INSERT INTO requests (request_id, origin, kind, target, op, status, attempts,"
                " created_at, created_by)"
                " VALUES ('r1', 'manual', 'manual', 'mcu-cpp-01', 'release', 'done', 1, 0, 'io')"
            )
        )
        conn.commit()
    engine.dispose()
    assert upgrade(path) == head_revision()
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT request_id, status, limited, applied FROM requests").fetchall()
    assert rows == [("r1", "done", None, None)]


def test_missing_db_is_pending_and_not_created(tmp_path: Path) -> None:
    path = tmp_path / "none.db"
    assert current_revision(path) is None
    with pytest.raises(MigrationError, match="app04 db upgrade"):
        check_migrated(path)
    assert not path.exists()


def test_unreadable_db_is_a_migration_error(tmp_path: Path) -> None:
    path = tmp_path / "broken.db"
    path.write_bytes(b"not a database" * 100)
    with pytest.raises(MigrationError, match="DB を開けない"):
        check_migrated(path)


async def test_pragmas_on_every_connection(
    write_engine: AsyncEngine, read_engine: AsyncEngine
) -> None:
    for engine in (write_engine, read_engine):
        async with engine.connect() as conn:
            values = {
                name: (await conn.execute(text(f"PRAGMA {name}"))).scalar_one()
                for name in ("journal_mode", "synchronous", "busy_timeout", "foreign_keys")
            }
        assert values == {
            "journal_mode": "wal",
            "synchronous": 1,  # NORMAL
            "busy_timeout": 5000,
            "foreign_keys": 1,
        }


async def test_reader_cannot_write(read_engine: AsyncEngine) -> None:
    async with read_engine.connect() as conn:
        with pytest.raises(OperationalError, match="readonly"):
            await conn.execute(text("DELETE FROM events"))
