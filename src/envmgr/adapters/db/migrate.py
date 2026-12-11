"""移行の適用と版の確認（Alembic）。どちらも同期で、イベントループを起動する前に呼ぶ。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import create_engine, event
from sqlalchemy.exc import DatabaseError
from sqlalchemy.pool import NullPool

from envmgr.adapters.db.engine import apply_pragmas, database_url

__all__ = ["MigrationError", "check_migrated", "current_revision", "head_revision", "upgrade"]


class MigrationError(RuntimeError):
    """未適用の移行がある、または DB を開けない。"""


def _script_location() -> Path:
    """パッケージに同梱した移行（envmgr/_migrations）か、リポジトリの migrations/。"""
    package = Path(__file__).resolve().parents[2]
    for candidate in (package / "_migrations", package.parents[1] / "migrations"):
        if (candidate / "env.py").is_file():
            return candidate
    raise FileNotFoundError("migrations/ が見つからない")


def _config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(_script_location()).replace("%", "%%"))
    config.set_main_option("path_separator", "os")
    return config


def head_revision() -> str:
    head = ScriptDirectory.from_config(_config()).get_current_head()
    assert head is not None
    return head


def upgrade(path: Path) -> str:
    """DB が無ければ作り、最新の移行まで適用する。適用後の版を返す。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(database_url(path, driver="pysqlite"), poolclass=NullPool)

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        # auto_vacuum は最初のテーブルを作る前にだけ変えられる（WAL にするより前に設定する）
        if cursor.execute("PRAGMA page_count").fetchone()[0] == 0:
            cursor.execute("PRAGMA auto_vacuum=INCREMENTAL")
        cursor.close()
        apply_pragmas(dbapi_connection)

    config = _config()
    try:
        with engine.connect() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            connection.commit()
    except (DatabaseError, CommandError) as exc:
        raise MigrationError(f"DB を開けない・移行できない: {path}: {exc}") from exc
    finally:
        engine.dispose()
    return head_revision()


def current_revision(path: Path) -> str | None:
    """適用済みの版。DB が無い・移行を一度も適用していなければ None（ファイルは作らない）。"""
    if not path.is_file():
        return None
    engine = create_engine(database_url(path, driver="pysqlite"), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            return MigrationContext.configure(connection).get_current_revision()
    except DatabaseError as exc:
        raise MigrationError(f"DB を開けない: {path}: {exc.orig}") from exc
    finally:
        engine.dispose()


def check_migrated(path: Path) -> str:
    """最新の版まで適用済みならその版を返す。違えば MigrationError。"""
    current, head = current_revision(path), head_revision()
    if current != head:
        raise MigrationError(
            f"DB の移行が適用されていない（{path}：いま {current or 'なし'}、必要 {head}）。"
            "`app04 db upgrade` を実行する"
        )
    return head
