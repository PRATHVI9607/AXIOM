"""POST /analyze/break: the real tests of a real project, run in a copy, on a local server only."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from axiom.api import analysis
from axiom.services.ast_service import collect_source_files, get_parser
from axiom.services.gnn_service import get_gnn
from tests.conftest import sql, write_files

pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="needs sys.monitoring")

COMMAND = f"{sys.executable} -m pytest -q -p no:cacheprovider"
FILES = {
    "app.py": """import os


def target():
    return 1


def caller():
    return target()


def copes():
    try:
        return target()
    except Exception:
        return 0


class Cart:
    @property
    def size(self):
        return target()

    @size.setter
    def size(self, value):
        self.value = value
""",
    "page.js": "function draw() { return 1 }\n",
    "test_app.py": """import os
import app


def test_caller():
    assert app.caller() == 1


def test_copes():
    assert app.copes() in (0, 1)


def test_size():
    assert app.Cart().size == 1


def test_it_does_not_see_the_settings_of_the_server():
    assert "DATABASE_URL" not in os.environ and "AXIOM_TEST_COMMAND" not in os.environ
    app.target()
""",
}


@pytest.fixture
def api(client, make_project, worker, set_env, tmp_path):
    """A local server with a test command, and one analyzed project."""
    root = tmp_path / "shop"
    root.mkdir()
    write_files(root, FILES)
    set_env(AXIOM_AUTH_REQUIRED="false", AXIOM_TEST_COMMAND=COMMAND)
    pid = make_project({}, root)
    functions = [f for p in collect_source_files(str(root)) for f in get_parser().parse_file(p)]
    worker.graphs[pid] = get_gnn().build_graph(functions)
    worker.functions[pid] = functions
    return Api(client, pid, functions, root)


class Api:
    """Calls the endpoint for one project."""

    def __init__(self, client: Any, pid: str, functions: list[Any], root: Path) -> None:
        self.client, self.pid, self.functions, self.root = client, pid, functions, root

    def id(self, name: str, nth: int = 0) -> str:
        return [f.id for f in self.functions if f.qualified_name == name][nth]

    def press(self, function_id: str, **extra: Any) -> Any:
        body = {"project_id": self.pid, "function_id": function_id, **extra}
        return self.client.post("/api/v1/analyze/break", json=body)

    def job(self, job_id: str) -> dict[str, Any]:
        out: dict[str, Any] = self.client.get(f"/api/v1/analyze/jobs/{job_id}").json()
        return out

    def wait(self, response: Any) -> dict[str, Any]:
        assert response.status_code == 200, response.text
        for _ in range(600):
            job = self.job(response.json()["job_id"])
            if job["status"] in ("done", "failed"):
                return job
            time.sleep(0.1)
        raise AssertionError(job)


def test_it_reports_what_really_breaks_with_the_ids_of_the_graph(api):
    before = {p: p.read_bytes() for p in api.root.rglob("*") if p.is_file()}
    job = api.wait(api.press(api.id("target")))
    assert job["status"] == "done", job["error"]
    out = job["result"]
    broke = {r["function_id"] for r in out["breaks"]}
    assert broke == {api.id("caller"), api.id("Cart.size")}
    assert [r["function_id"] for r in out["copes"]] == [api.id("copes")]
    assert out["tests_run"] == 4 and out["complete"]
    assert {p: p.read_bytes() for p in api.root.rglob("*") if p.is_file()} == before


def test_two_functions_of_one_name_are_told_apart(api):
    getter, setter = api.id("Cart.size"), api.id("Cart.size", 1)
    assert api.wait(api.press(getter))["result"]["tests_run"] == 1
    job = api.wait(api.press(setter))
    assert job["status"] == "failed" and "no test runs this function" in job["error"]


def test_a_command_in_the_request_is_ignored(api, tmp_path):
    ran = tmp_path / "ran"
    extra = {"command": f"touch {ran}", "test_command": f"touch {ran}"}
    assert api.wait(api.press(api.id("target"), **extra))["status"] == "done"
    assert not ran.exists()


def test_it_is_off_without_a_command_and_refused_with_auth(api, set_env, make_user):
    set_env(AXIOM_TEST_COMMAND="")
    r = api.press(api.id("target"))
    assert r.status_code == 409 and "AXIOM_TEST_COMMAND" in r.json()["detail"]
    set_env(AXIOM_TEST_COMMAND='pytest "')
    assert "is not a command" in api.press(api.id("target")).json()["detail"]
    set_env(AXIOM_TEST_COMMAND=COMMAND, AXIOM_AUTH_REQUIRED="true")
    assert api.press(api.id("target")).status_code == 401
    uid, headers = make_user()
    body = {"project_id": api.pid, "function_id": api.id("target")}
    r = api.client.post("/api/v1/analyze/break", json=body, headers=headers)
    assert r.status_code == 404, "someone else's project"
    sql("UPDATE projects SET owner_id = ? WHERE id = ?", uid, api.pid)
    r = api.client.post("/api/v1/analyze/break", json=body, headers=headers)
    assert r.status_code == 403


def test_bad_input(api, worker):
    assert api.press("sha256:nope").status_code == 404
    assert api.press(api.id("draw")).status_code == 422
    assert api.client.post("/api/v1/analyze/break", json={}).status_code == 422
    target = api.id("target")
    worker.graphs.clear()
    assert api.press(target).status_code == 409


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_one_at_a_time_and_stopping_the_server_stops_the_tests(api, tmp_path, monkeypatch):
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    monkeypatch.setenv("TMPDIR", str(temporary))
    pid_file = tmp_path / "pid"
    hang = f"""import os, time
import app


def test_hangs():
    app.target()
    open({str(pid_file)!r}, "w").write(str(os.getpid()))
    time.sleep(600)
"""
    write_files(api.root, {"test_app.py": hang})
    job_id = api.press(api.id("target")).json()["job_id"]
    for _ in range(300):
        if pid_file.exists() and pid_file.read_text():
            break
        time.sleep(0.1)
    pid = int(pid_file.read_text())
    assert _alive(pid)
    assert api.job(job_id)["result"] == {"progress": "healthy run"}
    r = api.press(api.id("target"))
    assert r.status_code == 409 and "wait" in r.json()["detail"]
    api.client.portal.call(analysis.stop_break)
    job = api.job(job_id)
    assert (job["status"], job["error"]) == ("failed", "the server stopped")
    assert not _alive(pid), "the tests outlived the server"
    assert not list(temporary.iterdir()), "a copy of the project was left behind"


def test_a_run_that_takes_too_long_is_stopped(api, monkeypatch):
    monkeypatch.setattr(analysis.break_run, "MAX_SECONDS", 0)
    job = api.wait(api.press(api.id("target")))
    assert job["status"] == "failed" and "choose fewer tests" in job["error"]
