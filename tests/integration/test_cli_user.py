"""`axiom user add|list`: the supported way to create a password login for `/auth/local`."""

from __future__ import annotations

import getpass
import io
import logging
import os
import secrets
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from axiom import cli

EMAIL = "admin@example.com"


def _new_password() -> str:
    return secrets.token_urlsafe(18)


@pytest.fixture(autouse=True)
def _schema_already_there(monkeypatch: pytest.MonkeyPatch) -> None:
    # conftest builds the test schema with create_all; the subprocess test runs real migrations
    monkeypatch.setattr(cli, "run_migrations", lambda: None)


def _add(monkeypatch: pytest.MonkeyPatch, password: str, *extra: str, email: str = EMAIL) -> int:
    monkeypatch.setattr(sys, "stdin", io.StringIO(password + "\n"))
    return cli.main(["user", "add", "--email", email, "--password-stdin", *extra])


def _login(client: Any, password: str) -> Any:
    return client.post("/api/v1/auth/local", json={"email": EMAIL, "password": password})


def test_add_then_login(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    password = _new_password()
    with caplog.at_level(logging.DEBUG):
        assert _add(monkeypatch, password, "--role", "admin") == 0
    body = _login(client, password).json()
    assert body["access_token"] and body["refresh_token"]
    me = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"}
    ).json()
    assert (me["email"], me["username"], me["role"]) == (EMAIL, "admin", "admin")
    assert password not in "".join(capsys.readouterr()) + caplog.text

    assert cli.main(["user", "list"]) == 0
    out = capsys.readouterr().out
    assert EMAIL in out and "admin" in out and "$2b$" not in out


def test_duplicate_email_is_rejected(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    first, second = _new_password(), _new_password()
    assert _add(monkeypatch, first) == 0
    assert _add(monkeypatch, second, email=EMAIL.upper()) == 2
    assert "already exists" in capsys.readouterr().err
    assert _login(client, first).status_code == 200
    assert _login(client, second).status_code == 401


def test_short_password_is_rejected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    password = _new_password()[:11]
    assert _add(monkeypatch, password) == 2
    err = capsys.readouterr().err
    assert "at least 12" in err and password not in err
    assert cli.main(["user", "list"]) == 0
    assert EMAIL not in capsys.readouterr().out


def test_invalid_email_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _add(monkeypatch, _new_password(), email="admin") == 2


@pytest.mark.parametrize("flag", ["--password", "--password-std"])
def test_password_is_never_an_argument(flag: str) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["user", "add", "--email", EMAIL, flag, _new_password()])
    assert exc.value.code == 2


def test_prompt_needs_matching_confirmation(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    password = _new_password()
    answers = iter([password, _new_password(), password, password])
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))
    assert cli.main(["user", "add", "--email", EMAIL]) == 2
    assert cli.main(["user", "add", "--email", EMAIL]) == 0
    assert _login(client, password).status_code == 200


def test_reset_password(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = _new_password(), _new_password()
    assert _add(monkeypatch, new, "--reset-password") == 2  # nobody to reset
    assert _add(monkeypatch, old, "--role", "admin") == 0
    assert _add(monkeypatch, new, "--reset-password", "--role", "developer") == 2
    assert _add(monkeypatch, new, "--reset-password") == 0
    assert _login(client, old).status_code == 401
    assert _login(client, new).status_code == 200


def test_real_process_migrates_a_fresh_database(tmp_path: Path) -> None:
    password = _new_password()
    db = tmp_path / "fresh" / "axiom.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db}"}
    proc = subprocess.run(
        [sys.executable, "-m", "axiom.cli", "user", "add", "--email", EMAIL, "--password-stdin"],
        input=password + "\n",
        capture_output=True,
        text=True,
        env=env,
        cwd=Path(__file__).resolve().parents[2],
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert password not in proc.stdout + proc.stderr
    con = sqlite3.connect(db)
    try:
        assert con.execute("SELECT version_num FROM alembic_version").fetchone()
        (stored,) = con.execute("SELECT password_hash FROM users").fetchone()
    finally:
        con.close()
    assert stored.startswith("$2b$") and password not in stored
