"""`alembic upgrade head` builds exactly the schema the models describe (SQLite)."""

from __future__ import annotations

import sqlite3
import warnings
from contextlib import closing

from sqlalchemy import create_engine, inspect


def _schema(engine):
    """Columns (type, nullability), keys, indexes and unique constraints per table."""
    insp = inspect(engine)
    out = {}
    for t in sorted(set(insp.get_table_names()) - {"alembic_version"}):
        columns = {c["name"]: (str(c["type"]), c["nullable"]) for c in insp.get_columns(t)}
        unique = {tuple(u["column_names"]) for u in insp.get_unique_constraints(t)}
        indexes = {(tuple(i["column_names"]), bool(i["unique"])) for i in insp.get_indexes(t)}
        keys = {
            (tuple(k["constrained_columns"]), k["referred_table"], k["options"].get("ondelete"))
            for k in insp.get_foreign_keys(t)
        }
        pk = tuple(insp.get_pk_constraint(t)["constrained_columns"])
        out[t] = {"columns": columns, "unique": unique, "idx": indexes, "fk": keys, "pk": pk}
    return out


def test_migrated_schema_equals_the_models(tmp_path, set_env):
    from axiom.cli import run_migrations
    from axiom.core.database import Base
    from axiom.models import db_models  # noqa: F401

    set_env(DATABASE_URL=f"sqlite+aiosqlite:///{tmp_path}/migrated.db")
    run_migrations()
    migrated = create_engine(f"sqlite:///{tmp_path}/migrated.db")
    declared = create_engine(f"sqlite:///{tmp_path}/declared.db")
    try:
        Base.metadata.create_all(declared)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            got, want = _schema(migrated), _schema(declared)
    finally:
        migrated.dispose()
        declared.dispose()
    assert set(got) == set(want)
    for table in want:
        for part in want[table]:
            assert got[table][part] == want[table][part], (table, part)


def test_existing_rows_survive_the_table_rebuilds(tmp_path, set_env):
    """SQLite alters a column by rebuilding its table, which must not cascade to child rows."""
    from alembic import command

    from axiom.cli import _alembic_config, run_migrations

    db = tmp_path / "old.db"
    set_env(DATABASE_URL=f"sqlite+aiosqlite:///{db}")
    command.upgrade(_alembic_config(), "0008_patch_source")
    rows = {
        "users": {"id": "u", "username": "u", "email": "u@x.io", "role": None},
        "projects": {"id": "p", "name": "p", "root_path": "/p", "owner_id": "u"},
        "functions": {
            "id": "f", "project_id": "p", "file_path": "a", "function_name": "a", "language": "py",
            "start_line": 1, "end_line": 2, "content_hash": "h",
        },
        "analysis_jobs": {"id": "j", "project_id": "p", "type": "full", "status": "done"},
        "patches": {
            "id": "a", "project_id": "p", "function_id": "f", "pattern": "x", "original_code": "a",
            "patched_code": "b", "confidence": 1.0, "status": "accepted",
        },
        "api_keys": {"id": "k", "user_id": "u", "key_hash": "h", "name": "ci"},
    }  # fmt: skip
    orphan = {"id": "o", "type": "full", "status": "done"}
    with closing(sqlite3.connect(db)) as con, con:
        for table, row in [*rows.items(), ("analysis_jobs", orphan)]:
            marks = ",".join("?" * len(row))
            con.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})", [*row.values()])
    run_migrations()
    with closing(sqlite3.connect(db)) as con:
        for table, row in rows.items():
            cols = [c for c, v in row.items() if v is not None]
            got = con.execute(f"SELECT {','.join(cols)} FROM {table}").fetchall()
            assert got == [tuple(row[c] for c in cols)], table
        assert con.execute("SELECT role FROM users").fetchone() == ("developer",)
        assert con.execute("SELECT languages, settings FROM projects").fetchone() == ("[]", "{}")
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    command.downgrade(_alembic_config(), "0008_patch_source")
