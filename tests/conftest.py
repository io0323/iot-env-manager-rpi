"""全テスト共通の設定。

プロセスの環境変数の APP04_* を消し、手元の設定がテストに混ざらないようにする。
"""

from __future__ import annotations

import os
import shutil
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from envmgr.adapters.db.engine import reader_engine, writer_engine
from envmgr.adapters.db.migrate import upgrade
from envmgr.adapters.db.repository import SqliteRepository
from envmgr.adapters.db.store import SqliteStore
from envmgr.constants import CREDENTIALS_DIRECTORY_ENV, SETTINGS_ENV_PREFIX


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in list(os.environ):
        if name.startswith(SETTINGS_ENV_PREFIX) or name == CREDENTIALS_DIRECTORY_ENV:
            monkeypatch.delenv(name)
    yield


@pytest.fixture(scope="session")
def migrated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """移行済みの空の DB（テストごとに写して使う）。"""
    path = tmp_path_factory.mktemp("db") / "template.db"
    upgrade(path)
    return path


@pytest.fixture
def db_path(migrated_template: Path, tmp_path: Path) -> Path:
    path = tmp_path / "app04.db"
    shutil.copy(migrated_template, path)
    return path


@pytest.fixture
async def write_engine(db_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = writer_engine(db_path)
    yield engine
    await engine.dispose()


@pytest.fixture
async def read_engine(db_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = reader_engine(db_path)
    yield engine
    await engine.dispose()


@pytest.fixture
def store(write_engine: AsyncEngine) -> SqliteStore:
    return SqliteStore(write_engine)


@pytest.fixture
def repository(read_engine: AsyncEngine) -> SqliteRepository:
    return SqliteRepository(read_engine)
