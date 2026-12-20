"""v0.9.1：要求の limited・applied（共通仕様 v0.2.9 #67）。前からある行は NULL（分からない）。"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("requests", sa.Column("limited", sa.Boolean(), nullable=True))
    op.add_column("requests", sa.Column("applied", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("requests", "applied")
    op.drop_column("requests", "limited")
