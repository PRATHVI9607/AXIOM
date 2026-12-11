"""Record who wrote a patch: patches.source ("template" or "llm").

Revision ID: 0008_patch_source
Revises: 0007_login_attempt_email
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_patch_source"
down_revision: str | None = "0007_login_attempt_email"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "patches",
        sa.Column("source", sa.String(), nullable=False, server_default="template"),
    )


def downgrade() -> None:
    op.drop_column("patches", "source")
