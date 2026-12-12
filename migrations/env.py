"""Alembic の環境。`app04 db upgrade`（envmgr.adapters.db.migrate）から接続を受け取って動く。"""

from __future__ import annotations

from alembic import context

from envmgr.adapters.db.models import Base


def run() -> None:
    connection = context.config.attributes.get("connection")
    if connection is None:
        raise RuntimeError("`app04 db upgrade` から実行する（接続を渡す）")
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        render_as_batch=True,  # SQLite は ALTER TABLE の機能が限られる
    )
    with context.begin_transaction():
        context.run_migrations()


run()
