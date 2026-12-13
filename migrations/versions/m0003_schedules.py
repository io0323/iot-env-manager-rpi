"""P4：スケジュールと実行の履歴。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schedules",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("trigger", sa.JSON(), nullable=False),
        sa.Column("action", sa.JSON(), nullable=False),
        sa.Column("skip_if", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("mode IN ('pulse', 'window')", name="ck_schedules_mode"),
        sa.PrimaryKeyConstraint("id"),
        sqlite_autoincrement=True,  # 消した ID を使い回さない
    )
    op.create_table(
        "schedule_runs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("schedule_id", sa.Integer(), nullable=False),
        sa.Column("planned_at", sa.Integer(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(), nullable=True),
        sa.Column("detail", sa.String(), nullable=True),
        sa.Column("action", sa.JSON(), nullable=False),
        sa.Column("ends_at", sa.Integer(), nullable=True),
        sa.Column("ended_at", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "result IN ('sent', 'done', 'failed', 'rejected', 'skipped', 'resumed')",
            name="ck_schedule_runs_result",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("schedule_id", "planned_at", name="uq_schedule_runs_planned"),
    )
    op.create_table(
        "schedule_run_renewals",
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("planned_at", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.CheckConstraint(
            "result IN ('sent', 'done', 'failed', 'rejected')",
            name="ck_schedule_run_renewals_result",
        ),
        sa.PrimaryKeyConstraint("run_id", "planned_at"),
        sqlite_with_rowid=False,
    )


def downgrade() -> None:
    for table in ("schedule_run_renewals", "schedule_runs", "schedules"):
        op.drop_table(table)
