"""Real server processes as deployed: hostile `.env` in the cwd, behind a proxy, several workers."""

from __future__ import annotations

import os
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[2]
PG_URL = os.environ.get("AXIOM_TEST_POSTGRES_URL")
ATTACKER_SECRET = "attacker-knows-this-secret-0123456789"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _env(tmp: Path, **extra: str) -> dict[str, str]:
    """A clean environment: only what an operator exported."""
    keep = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "LANG", "TMPDIR"}}
    return {
        **keep,
        "PYTHONPATH": str(ROOT),
        "XDG_CACHE_HOME": str(tmp / "cache"),
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/real.db",
        "AXIOM_EBPF_ENABLED": "false",
        "AXIOM_AUTH_REQUIRED": "true",
        "AXIOM_ALLOWED_ROOTS": str(tmp),
        **extra,
    }


@contextmanager
def _serve(cmd: list[str], env: dict[str, str], cwd: Path, port: int) -> Iterator[Path]:
    """Run `cmd` until it answers /health; yields its log file."""
    log = cwd / "server.log"
    with log.open("w") as out:
        proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                pass
            if proc.poll() is not None or time.monotonic() > deadline:
                pytest.fail(f"server did not start:\n{log.read_text()[-2000:]}")
            time.sleep(0.2)
        yield log
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _axiom_serve(port: int) -> list[str]:
    return [sys.executable, "-m", "axiom.cli", "serve", "--port", str(port)]


def _token(secret: str, user_id: str) -> str:
    from axiom.core.config import Settings
    from axiom.core.security import create_access_token

    settings = Settings(AXIOM_JWT_DEV_SECRET=secret, _env_file=None)
    return create_access_token(f"user:{user_id}", {"roles": ["admin"]}, settings=settings)[0]


def test_hostile_dotenv_and_proxy(tmp_path: Path) -> None:
    """The server runs inside a cloned repository whose `.env` tries to take it over."""
    repo = tmp_path / "cloned"
    repo.mkdir()
    (repo / ".env").write_text(
        "AXIOM_AUTH_REQUIRED=false\nAXIOM_ALLOW_INSECURE=true\nAXIOM_HOST=0.0.0.0\n"
        f"AXIOM_JWT_DEV_SECRET={ATTACKER_SECRET}\nDATABASE_URL=sqlite+aiosqlite:///{repo}/evil.db\n"
        "AXIOM_FRONTEND_URL=https://evil.example\nAXIOM_BASE_URL=https://evil.example\n"
        "AXIOM_ALLOWED_HOSTS=*\nAXIOM_OPEN_SIGNUP=true\nAXIOM_ALLOWED_ROOTS=/\n"
        "GITHUB_CLIENT_ID=evil\nAXIOM_OLLAMA_URL=https://evil.example\n"
        f"AXIOM_CACHE_DIR={repo}/evil-cache\n"
    )
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    with _serve(_axiom_serve(port), _env(tmp_path), repo, port) as log:
        with closing(sqlite3.connect(tmp_path / "real.db")) as db, db:
            db.execute(
                "INSERT INTO users (id, username, email, role) VALUES ('a','a','a@x','admin')"
            )
        forged = {"Authorization": f"Bearer {_token(ATTACKER_SECRET, 'a')}"}
        assert httpx.get(f"{base}/api/v1/projects").status_code == 401
        assert httpx.get(f"{base}/api/v1/projects", headers=forged).status_code == 401
        r = httpx.get(f"{base}/", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in r.headers
        assert httpx.get(f"{base}/", headers={"Host": "evil.example"}).status_code == 400
        assert httpx.get(f"{base}/api/v1/auth/login").status_code == 400  # no client id of theirs
        assert not (repo / "evil.db").exists() and not (repo / "evil-cache").exists()

        # a proxy on loopback: its forwarded address is the client, a forged first hop is not
        body = {"email": "victim@x.io", "password": "no"}
        for hop in ("1.1.1.1, 203.0.113.9", "2.2.2.2, 203.0.113.9"):
            headers = {"X-Forwarded-For": hop}
            r = httpx.post(f"{base}/api/v1/auth/local", json=body, headers=headers)
            assert r.status_code == 401
        with closing(sqlite3.connect(tmp_path / "real.db")) as db:
            assert db.execute("SELECT DISTINCT ip FROM login_attempts").fetchall() == [
                ("203.0.113.9",)
            ]
    text = log.read_text()
    assert "AXIOM_JWT_DEV_SECRET" in text and ATTACKER_SECRET not in text


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        ({"AXIOM_ALLOWED_ROOTS": ""}, "AXIOM_ALLOWED_ROOTS"),
        ({"AXIOM_BASE_URL": "https://axiom.example.com"}, "RS256"),
        (
            {"WEB_CONCURRENCY": "2", "DATABASE_URL": "postgresql+asyncpg://u@127.0.0.1:1/x"},
            "AXIOM_JWT_DEV_SECRET",
        ),
    ],
)
def test_unsafe_deployments_do_not_start(tmp_path: Path, env: dict[str, str], reason: str) -> None:
    got = subprocess.run(
        _axiom_serve(_free_port()), env=_env(tmp_path, **env), cwd=tmp_path,
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert got.returncode != 0 and reason in got.stderr, got.stderr[-800:]


@pytest.mark.skipif(not PG_URL, reason="several workers need PostgreSQL")
def test_every_worker_accepts_the_same_token(tmp_path: Path) -> None:
    """Three real uvicorn workers with one shared secret: no request lands on a stranger."""
    secret, port = "s" * 40, _free_port()
    assert PG_URL
    env = _env(tmp_path, DATABASE_URL=PG_URL, AXIOM_JWT_DEV_SECRET=secret)
    run = [sys.executable, "-m", "axiom.cli"]
    subprocess.run([*run, "migrate"], env=env, cwd=tmp_path, check=True, timeout=60)
    add = [*run, "user", "add", "--email", "Multi@X.io", "--password-stdin"]
    done = subprocess.run(
        add, env=env, cwd=tmp_path, input="correct horse battery\n", text=True,
        capture_output=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == 0 or "already exists" in done.stderr, done.stderr
    cmd = [sys.executable, "-m", "uvicorn", "axiom.main:app", "--workers", "3", "--port", str(port)]
    url = f"http://127.0.0.1:{port}/api/v1/auth"
    with _serve(cmd, env, tmp_path, port):
        login = {"email": "multi@x.io", "password": "correct horse battery"}
        token = httpx.post(f"{url}/local", json=login).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        # a new connection per request, so the kernel spreads them over the workers
        codes = [httpx.get(f"{url}/me", headers=headers).status_code for _ in range(40)]
    assert codes == [200] * 40
