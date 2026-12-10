"""Rate-limit logins per (ip, email): login_attempts.email.

Revision ID: 0007_login_attempt_email
Revises: 0006_login_attempts
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_login_attempt_email"
down_revision: str | None = "0006_login_attempts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("login_attempts", sa.Column("email", sa.String(320), nullable=True))
    op.create_index("ix_login_attempts_email", "login_attempts", ["email"])


def downgrade() -> None:
    op.drop_index("ix_login_attempts_email", "login_attempts")
    op.drop_column("login_attempts", "email")
