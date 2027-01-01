"""Store users.email in one spelling (trimmed, lower case), so a login cannot miss by case.

Revision ID: 0009_canonical_emails
Revises: 0008_patch_source
Create Date: 2027-01-01
"""

from collections import defaultdict
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_canonical_emails"
down_revision: str | None = "0008_patch_source"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_users = sa.table("users", sa.column("id", sa.String), sa.column("email", sa.String))


def upgrade() -> None:
    """Rewrite emails; refuse when two accounts would share one (which to keep is not ours)."""
    bind = op.get_bind()
    ids = defaultdict(list)  # in Python: SQLite's lower() handles ASCII only
    rows = bind.execute(sa.select(_users.c.id, _users.c.email).order_by(_users.c.id)).all()
    for user_id, email in rows:
        ids[email.strip().lower()].append(user_id)
    clashes = [" and ".join(v) for v in ids.values() if len(v) > 1]
    if clashes:
        raise RuntimeError(
            "Accounts whose emails differ only in case or spaces (user ids): "
            + "; ".join(clashes)
            + ". Change or delete all but one of each in the users table, then migrate again."
        )
    for user_id, email in rows:
        if email != (canonical := email.strip().lower()):
            bind.execute(sa.update(_users).where(_users.c.id == user_id).values(email=canonical))


def downgrade() -> None:
    """Nothing to undo: the original spelling is not kept."""
