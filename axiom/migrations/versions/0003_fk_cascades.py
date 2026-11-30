"""Add ON DELETE rules (cascade at the DB level) and patches.description.

Revision ID: 0003_fk_cascades
Revises: 0002_graph_snapshots
Create Date: 2026-11-30
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_fk_cascades"
down_revision: Union[str, None] = "0002_graph_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONVENTION = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}

# (table, column, referred table, ondelete)
_FKS = [
    ("analysis_jobs", "project_id", "projects", "CASCADE"),
    ("patches", "project_id", "projects", "CASCADE"),
    ("patches", "function_id", "functions", "SET NULL"),
    ("api_keys", "user_id", "users", "CASCADE"),
    ("api_keys", "project_id", "projects", "CASCADE"),
]


def _swap(ondelete_from_spec: bool) -> None:
    """Drop each FK and recreate it with (or without) its ON DELETE rule."""
    sqlite = op.get_bind().dialect.name == "sqlite"
    for table, col, ref, ondelete in _FKS:
        name = (
            f"fk_{table}_{col}_{ref}" if sqlite else f"{table}_{col}_fkey"
        )  # sqlite: convention name; postgres: default name
        with op.batch_alter_table(
            table, naming_convention=_CONVENTION if sqlite else None
        ) as batch:
            batch.drop_constraint(name, type_="foreignkey")
            batch.create_foreign_key(
                name, ref, [col], ["id"], ondelete=ondelete if ondelete_from_spec else None
            )


def upgrade() -> None:
    with op.batch_alter_table("patches") as batch:
        batch.add_column(sa.Column("description", sa.Text, nullable=True))
    _swap(True)


def downgrade() -> None:
    _swap(False)
    with op.batch_alter_table("patches") as batch:
        batch.drop_column("description")
