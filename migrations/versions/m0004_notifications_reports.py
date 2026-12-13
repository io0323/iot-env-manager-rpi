"""P5：通知とレポート。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("dedupe_key", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("body", sa.String(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.Column("sent_at", sa.Integer(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.CheckConstraint(
            "channel IN ('discord', 'email', 'none')", name="ck_notifications_channel"
        ),
        sa.CheckConstraint(
            "kind IN ('alert', 'recovery', 'report', 'test')", name="ck_notifications_kind"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'off')", name="ck_notifications_status"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_notifications_created_at", "notifications", ["created_at", "id"])
    op.create_index("ix_notifications_dedupe_key", "notifications", ["dedupe_key", "id"])
    op.create_table(
        "reports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("period_start", sa.Integer(), nullable=False),
        sa.Column("period_end", sa.Integer(), nullable=False),
        sa.Column("path", sa.String(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.CheckConstraint("kind IN ('daily', 'weekly')", name="ck_reports_kind"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("kind", "period_start", name="uq_reports_period"),
    )


def downgrade() -> None:
    op.drop_table("reports")
    op.drop_index("ix_notifications_dedupe_key", "notifications")
    op.drop_index("ix_notifications_created_at", "notifications")
    op.drop_table("notifications")
