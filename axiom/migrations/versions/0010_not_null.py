"""Enforce NOT NULL where the models declare it; the first migrations left those columns nullable.

Revision ID: 0010_not_null
Revises: 0009_canonical_emails
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_not_null"
down_revision: str | None = "0009_canonical_emails"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ID = sa.String(36)
_TIME = sa.DateTime(timezone=True)
_NOW = sa.func.now()

# table -> [(column, type, value for rows that hold NULL)]; None = the row is deleted, because a
# row without its project or user cannot be reached through the API.
_COLUMNS: dict[str, list[tuple[str, sa.types.TypeEngine, object]]] = {
    "users": [("role", sa.String(), "developer"), ("created_at", _TIME, _NOW)],
    "projects": [
        ("languages", sa.JSON(), []),
        ("settings", sa.JSON(), {}),
        ("created_at", _TIME, _NOW),
        ("updated_at", _TIME, _NOW),
    ],
    "functions": [
        ("project_id", _ID, None),
        ("current_risk", sa.Float(), 0.0),
        ("created_at", _TIME, _NOW),
    ],
    "analysis_jobs": [
        ("project_id", _ID, None),
        ("status", sa.String(), "failed"),
        ("created_at", _TIME, _NOW),
    ],
    "patches": [
        ("project_id", _ID, None),
        ("verified", sa.Boolean(), False),
        ("status", sa.String(), "pending"),
        ("created_at", _TIME, _NOW),
    ],
    "api_keys": [("user_id", _ID, None), ("created_at", _TIME, _NOW)],
    "graph_snapshots": [("updated_at", _TIME, _NOW)],
    "health_history": [("created_at", _TIME, _NOW)],
}


def _alter(nullable: bool) -> None:
    for table, columns in _COLUMNS.items():
        with op.batch_alter_table(table) as batch:
            for name, type_, _ in columns:
                batch.alter_column(name, existing_type=type_, nullable=nullable)


def upgrade() -> None:
    """Fill or delete rows holding NULL, then forbid it."""
    for table, columns in _COLUMNS.items():
        for name, type_, value in columns:
            column = sa.column(name, type_)
            target = sa.table(table, column)
            if value is None:
                op.execute(sa.delete(target).where(column.is_(None)))
            else:
                op.execute(sa.update(target).where(column.is_(None)).values({name: value}))
    _alter(nullable=False)


def downgrade() -> None:
    _alter(nullable=True)
