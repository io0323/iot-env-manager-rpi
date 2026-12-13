"""SQLite への接続（詳細設計 第5章）。書き込み用は1接続だけ、読み出し用は別のプール。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from envmgr.constants import SQLITE_BUSY_TIMEOUT_MS

__all__ = [
    "CONNECTION_PRAGMAS",
    "apply_pragmas",
    "database_url",
    "reader_engine",
    "sync_reader_engine",
    "writer_engine",
]

CONNECTION_PRAGMAS: Final[tuple[str, ...]] = (
    f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}",
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
)
"""接続のたびに設定する。auto_vacuum は DB を作るときだけ（migrate.py）。"""


def apply_pragmas(dbapi_connection: Any, *extra: str) -> None:
    cursor = dbapi_connection.cursor()
    try:
        for pragma in (*CONNECTION_PRAGMAS, *extra):
            cursor.execute(pragma)
    finally:
        cursor.close()


def database_url(path: Path, *, driver: str = "aiosqlite") -> URL:
    return URL.create(f"sqlite+{driver}", database=str(path))


def _set_pragmas(engine: Engine, *pragmas: str) -> None:
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        apply_pragmas(dbapi_connection, *pragmas)


def _engine(path: Path, *pragmas: str, **options: Any) -> AsyncEngine:
    engine = create_async_engine(database_url(path), **options)
    _set_pragmas(engine.sync_engine, *pragmas)
    return engine


def writer_engine(path: Path) -> AsyncEngine:
    """DbWriter だけが使う。接続は1本。"""
    return _engine(path, pool_size=1, max_overflow=0)


def reader_engine(path: Path) -> AsyncEngine:
    """参照用。書き込みはできない。"""
    return _engine(path, "PRAGMA query_only=ON")


def sync_reader_engine(path: Path) -> Engine:
    """分析とレポート（pandas）用の同期の参照。書き込みはできない。"""
    engine = create_engine(database_url(path, driver="pysqlite"))
    _set_pragmas(engine, "PRAGMA query_only=ON")
    return engine
