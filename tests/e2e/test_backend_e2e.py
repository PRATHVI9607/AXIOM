"""Backend e2e: real `uvicorn axiom.main:app` subprocess, SQLite, auth required, no eBPF/network."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx
import pytest

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

USER_ID = "e2e-user"
SECRET = "e2e-secret-key-that-is-long-enough-for-hs256"
ROOT = Path(__file__).resolve().parents[2]

FILES = {
    "core.py": "def helper(x):\n    return x * 2\n\n\ndef handle(x):\n    return helper(x) + 1\n",
    "other.py": "from core import handle\n\n\ndef entry(v):\n    return handle(v)\n",
    "vuln.py": (
        "import sqlite3\n\n\ndef find(path, name):\n"
        "    cur = sqlite3.connect(path).cursor()\n"
        "    cur.execute(\"SELECT * FROM users WHERE name = '%s'\" % name)\n"
        "    return cur.fetchall()\n"
    ),
}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    tmp = tmp_path_factory.mktemp("e2e")
    port = _free_port()
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/e2e.db",
        "AXIOM_EBPF_ENABLED": "false",
        "AXIOM_AIR_GAPPED": "true",
        "AXIOM_EMBED_PROVIDER": "local",
        "AXIOM_AUTH_REQUIRED": "true",
        "AXIOM_ALLOWED_ROOTS": str(tmp_path_factory.getbasetemp()),
        "AXIOM_ALLOWED_HOSTS": "127.0.0.1",
        "AXIOM_ALLOW_INSECURE": "false",
        "AXIOM_JWT_DEV_SECRET": SECRET,
        "AXIOM_HOST": "127.0.0.1",
        "CHROMA_URL": "",
    }
    # `axiom serve` = validate config + run migrations + uvicorn (the real startup path).
    log = (tmp / "server.log").open("w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "axiom.cli", "serve", "--port", str(port), "--log-level", "warning"],
        env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
    )  # fmt: skip
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"server exited early:\n{(tmp / 'server.log').read_text()[-2000:]}")
            try:
                if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                    break
            except httpx.TransportError:
                time.sleep(0.3)
        else:
            pytest.fail("server did not become healthy")
        # Auth is required, so the principal must be a real row (tables exist after migrate).
        # closing(): sqlite3's own context manager commits but never closes.
        with closing(sqlite3.connect(tmp / "e2e.db")) as db, db:
            db.execute(
                "INSERT INTO users (id, username, email, role) VALUES (?, ?, ?, ?)",
                (USER_ID, "e2e", "e2e@example.com", "developer"),
            )
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


@pytest.fixture(scope="module")
def token() -> str:
    from axiom.core.config import Settings
    from axiom.core.security import create_access_token

    settings = Settings(AXIOM_JWT_DEV_SECRET=SECRET, _env_file=None)  # type: ignore[call-arg]
    tok, _ = create_access_token(
        f"user:{USER_ID}", {"username": "e2e", "roles": ["developer"]}, settings=settings
    )
    return tok


@pytest.fixture(scope="module")
def api(server: str, token: str) -> Iterator[httpx.Client]:
    with httpx.Client(
        base_url=f"{server}/api/v1", headers={"Authorization": f"Bearer {token}"}, timeout=30
    ) as c:
        yield c


def _wait_job(api: httpx.Client, job_id: str) -> dict:
    deadline = time.time() + 90
    while time.time() < deadline:
        job = api.get(f"/analyze/jobs/{job_id}").json()
        if job["status"] in ("done", "failed"):
            assert job["status"] == "done", job
            return job
        time.sleep(0.2)
    pytest.fail("analysis job timed out")


def test_unauthenticated_is_rejected(server: str) -> None:
    assert httpx.get(f"{server}/api/v1/projects").status_code == 401


def test_full_flow(api: httpx.Client, server: str, token: str, tmp_path_factory) -> None:
    from websockets.sync.client import connect

    proj = tmp_path_factory.mktemp("proj")
    for name, body in FILES.items():
        (proj / name).write_text(body)

    r = api.post("/projects", json={"name": "e2e", "root_path": str(proj), "languages": []})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]

    # Analyze the workspace; observe the WebSocket health_update for the same job.
    ws_url = server.replace("http", "ws") + f"/ws/{pid}"
    with connect(ws_url, open_timeout=10) as ws:
        ws.send(json.dumps({"type": "auth", "token": token}))
        assert json.loads(ws.recv(timeout=10)) == {"type": "ready", "version": 0}
        job_id = api.post("/analyze/workspace", params={"project_id": pid}).json()["job_id"]
        got_update = False
        end = time.time() + 60
        while time.time() < end and not got_update:
            evt = json.loads(ws.recv(timeout=30))
            assert evt.get("project_id", pid) == pid
            if evt["type"] == "analysis_failed":
                pytest.fail(evt)
            got_update = evt["type"] == "health_update" and evt["job_id"] == job_id
        assert got_update, "no health_update event"
    _wait_job(api, job_id)

    graph = api.get(f"/graph/{pid}").json()
    labels = {n["label"].split(".")[-1]: n for n in graph["nodes"]}
    assert {"helper", "handle", "entry", "find"} <= set(labels)
    assert graph["edges"], "expected call edges"

    # Blast radius: callers of helper include handle (and transitively entry).
    fn = api.post(
        "/analyze/function", json={"project_id": pid, "function_id": labels["helper"]["id"]}
    )
    assert fn.status_code == 200, fn.text
    affected = {e["function_name"].split(".")[-1] for e in fn.json()["blast_radius"]}
    assert "handle" in affected

    # Incremental edit of one file must MERGE: other files' functions survive.
    (proj / "core.py").write_text(FILES["core.py"] + "\n\ndef extra():\n    return 1\n")
    job = api.post("/analyze/file", json={"project_id": pid, "file_path": "core.py"}).json()
    _wait_job(api, job["job_id"])
    after = {n["label"].split(".")[-1] for n in api.get(f"/graph/{pid}").json()["nodes"]}
    assert {"extra", "entry", "find", "helper"} <= after, after

    # Patches for the SQL-injection file, verified.
    pr = api.post(f"/patches/{pid}/generate", json={"file_path": "vuln.py"})
    assert pr.status_code == 200, pr.text
    patches = pr.json()
    assert patches and any(p["verified"] for p in patches), patches
    verified = next(p for p in patches if p["verified"])
    compile(verified["patched"], "patched.py", "exec")

    # Path traversal outside the project root is refused.
    assert (
        api.post(f"/patches/{pid}/generate", json={"file_path": "/etc/passwd"}).status_code == 400
    )

    # Delete the project -> gone.
    assert api.delete(f"/projects/{pid}").status_code == 204
    assert api.get(f"/projects/{pid}").status_code == 404
    assert api.get(f"/graph/{pid}").status_code == 404


def test_cli_check_gates_only_new_risk_and_reuses_its_cache(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "core.py").write_text(FILES["core.py"])
    (repo / ".gitignore").write_text(".axiom/\n")
    git = ("git", "-C", str(repo), "-c", "user.name=e2e", "-c", "user.email=e2e@example.com")

    def commit(*first: tuple[str, ...]) -> None:
        for args in (*first, ("add", "-A"), ("commit", "-qm", "change")):
            subprocess.run([*git, *args], check=True)

    commit(("init", "-q"))
    env = {**os.environ, "PYTHONPATH": str(ROOT), "AXIOM_AIR_GAPPED": "true"}
    env.pop("AXIOM_CACHE_DIR", None)

    def check() -> tuple[int, dict]:
        done = subprocess.run(
            [sys.executable, "-m", "axiom.cli", "check", ".", "--base", "HEAD~1",
             "--fail-on-new", "--format", "json"],
            cwd=repo, env=env, capture_output=True, text=True, timeout=120,
        )  # fmt: skip
        assert done.returncode in (0, 1), done.stderr
        return done.returncode, json.loads(done.stdout)

    (repo / "safe.py").write_text("def double(x):\n    return x * 2\n")
    commit()
    code, report = check()
    assert (code, report["failed"], report["findings"]) == (0, False, [])

    (repo / "vuln.py").write_text(FILES["vuln.py"])
    commit()
    code, report = check()
    assert (code, report["failed"]) == (1, True)
    assert [Path(f["file"]).name for f in report["findings"]] == ["vuln.py"]
    assert any(p["verified"] for p in report["findings"][0]["patches"])

    def entries() -> dict[Path, int]:
        # a miss rewrites its entry through os.replace, which changes the inode
        return {p: p.stat().st_ino for p in (repo / ".axiom" / "cache").glob("??/*")}

    before = entries()
    assert before
    assert check() == (code, report)
    assert entries() == before
