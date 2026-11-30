"""Health score history per graph version (dashboard trends).

Revision ID: 0005_health_history
Revises: 0004_revoked_tokens
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_health_history"
down_revision: str | None = "0004_revoked_tokens"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "health_history",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "project_id",
            sa.String(36),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("score", sa.Float, nullable=False),
        sa.Column("high", sa.Integer, nullable=False, server_default="0"),
        sa.Column("medium", sa.Integer, nullable=False, server_default="0"),
        sa.Column("low", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_health_history_project_id", "health_history", ["project_id"])
    op.create_index("ix_health_history_created_at", "health_history", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_health_history_created_at", table_name="health_history")
    op.drop_index("ix_health_history_project_id", table_name="health_history")
    op.drop_table("health_history")
