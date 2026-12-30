"""SQLite deployments are single-process: a second server process on the same database must fail."""

from __future__ import annotations

import errno
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from axiom.core import database
from axiom.core.config import get_settings
from axiom.core.security import validate_startup
from axiom.main import app
from tests.conftest import PG_URL

CHART = Path(__file__).resolve().parents[2] / "k8s" / "helm" / "axiom"


@pytest.mark.skipif(bool(PG_URL), reason="SQLite only")
def test_second_server_on_the_same_sqlite_database_refuses_to_start():
    with TestClient(app), pytest.raises(RuntimeError, match="already serving"), TestClient(app):
        pass
    with TestClient(app):  # released on shutdown
        pass


def test_web_concurrency_with_sqlite_is_refused(set_env):
    set_env(WEB_CONCURRENCY="2", DATABASE_URL="sqlite+aiosqlite:///./x.db")
    with pytest.raises(RuntimeError, match="one worker process"):
        validate_startup(get_settings(), "127.0.0.1")
    set_env(DATABASE_URL="postgresql+asyncpg://u@h/db")
    validate_startup(get_settings(), "127.0.0.1")


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm not installed")
def test_chart_refuses_replicas_on_sqlite():
    base = [
        "helm",
        "template",
        "r",
        str(CHART),
        "--set",
        "secrets.values.jwtPrivateKey=a,secrets.values.jwtPublicKey=b",
        "--set",
        "secrets.values.databaseUrl=sqlite+aiosqlite:////data/axiom.db,postgres.enabled=false",
    ]
    assert subprocess.run(base, capture_output=True, check=False).returncode == 0
    out = subprocess.run(
        [*base, "--set", "replicaCount=2"], capture_output=True, text=True, check=False
    )
    assert out.returncode != 0 and "SQLite" in out.stderr


@pytest.mark.skipif(bool(PG_URL) or sys.platform == "win32", reason="POSIX flock")
@pytest.mark.parametrize(
    ("code", "message"),
    [
        (errno.EAGAIN, "already serving"),
        (errno.EACCES, "already serving"),
        (errno.ENOLCK, "does not support file locks"),
        (errno.EOPNOTSUPP, "does not support file locks"),
    ],
)
def test_lock_errors_say_what_actually_went_wrong(monkeypatch, code, message):
    import fcntl

    def refuse(*_args):
        raise OSError(code, "nope")

    monkeypatch.setattr(fcntl, "flock", refuse)
    with pytest.raises(RuntimeError, match=message), database.single_process_lock():
        pass
