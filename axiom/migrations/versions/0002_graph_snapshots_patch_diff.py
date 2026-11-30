"""Persisted graph snapshots; patch location + diff columns.

Revision ID: 0002_graph_snapshots
Revises: 0001_initial
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_graph_snapshots"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "graph_snapshots",
        sa.Column(
            "project_id",
            sa.String(36),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("node_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("edge_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("health", sa.Float, nullable=False, server_default="1.0"),
        sa.Column("payload", sa.LargeBinary, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    with op.batch_alter_table("patches") as batch:
        batch.add_column(sa.Column("file_path", sa.String, nullable=True))
        batch.add_column(sa.Column("line", sa.Integer, nullable=True))
        batch.add_column(sa.Column("diff", sa.Text, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("patches") as batch:
        batch.drop_column("diff")
        batch.drop_column("line")
        batch.drop_column("file_path")
    op.drop_table("graph_snapshots")
