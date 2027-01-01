"""Migration 0009: stored emails become canonical; look-alike accounts stop the upgrade."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest


@pytest.fixture
def old_db(tmp_path, set_env):
    from alembic import command

    from axiom.cli import _alembic_config

    db = tmp_path / "m.db"
    set_env(DATABASE_URL=f"sqlite+aiosqlite:///{db}")
    cfg = _alembic_config()
    command.upgrade(cfg, "0008_patch_source")

    def _run(emails):
        with closing(sqlite3.connect(db)) as con, con:
            for i, e in enumerate(emails):
                con.execute(
                    "INSERT INTO users (id, username, email, role) VALUES (?,?,?,'developer')",
                    (f"id{i}", "u", e),
                )
        command.upgrade(cfg, "head")
        with closing(sqlite3.connect(db)) as con:
            return [r[0] for r in con.execute("SELECT email FROM users ORDER BY id")]

    return _run


def test_emails_become_canonical(old_db):
    assert old_db([" Bob@X.io", "eve@x.io", "ÉVA@x.io"]) == ["bob@x.io", "eve@x.io", "éva@x.io"]


def test_look_alike_accounts_stop_the_upgrade(old_db):
    with pytest.raises(RuntimeError, match="id0.*id1"):
        old_db(["Bob@x.io", "bob@x.io"])
