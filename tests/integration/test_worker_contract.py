"""The API on the real analysis worker, and FakeWorker held to the real one's interface."""

from __future__ import annotations

import inspect
import subprocess
import sys
import time

import pytest

from axiom.workers.analysis_worker import AnalysisWorker
from tests.conftest import FakeWorker, write_files

FILES = {
    "core.py": "def helper(x):\n    return x * 2\n\n\ndef handle(x):\n    return helper(x) + 1\n",
    "other.py": "from core import handle\n\n\ndef entry(v):\n    return handle(v)\n",
    "vuln.py": (
        "import sqlite3\nfrom flask import request\n\n\ndef find():\n"
        "    cur = sqlite3.connect('x').cursor()\n"
        "    cur.execute(f\"SELECT * FROM t WHERE n = '{request.args['n']}'\")\n"
    ),
}


def test_fake_worker_matches_the_real_interface():
    """Every public FakeWorker method exists on the real worker and takes the same arguments."""
    for name, fake in inspect.getmembers(FakeWorker, inspect.isfunction):
        if name.startswith("_"):
            continue
        real = getattr(AnalysisWorker, name, None)
        assert real is not None, f"FakeWorker.{name} does not exist on AnalysisWorker"
        assert inspect.iscoroutinefunction(fake) == inspect.iscoroutinefunction(real), name
        want = {p.name: p.kind for p in inspect.signature(real).parameters.values()}
        for p in inspect.signature(fake).parameters.values():
            if p.name != "self" and p.kind is not p.VAR_KEYWORD:
                assert want.get(p.name) == p.kind, f"{name}({p.name})"


def test_the_fake_worker_is_gone_after_the_test_that_used_it():
    """In a fresh process: importing the API while it was patched kept the fake for good."""
    script = (
        "import pytest\nfrom tests.conftest import worker\n"
        "with pytest.MonkeyPatch.context() as patch:\n"
        "    worker.__wrapped__(patch) if hasattr(worker, '__wrapped__') else "
        "worker._get_wrapped_function()(patch)\n"
        "from axiom.api import analysis, graph, insights, projects, search\n"
        "from axiom.workers import analysis_worker\n"
        "for m in (analysis, graph, insights, projects, search):\n"
        "    assert m.get_worker is analysis_worker.get_worker, m.__name__\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.fixture
def real(make_user, tmp_path):
    """(client, headers, project id, root) of a project analysed by the real worker."""
    from fastapi.testclient import TestClient

    from axiom.main import app

    root = tmp_path / "proj"
    write_files(root, FILES)
    _, headers = make_user()
    with TestClient(app, base_url="http://127.0.0.1", headers=headers) as c:
        body = {"name": "real", "root_path": str(root), "languages": []}
        pid = c.post("/api/v1/projects", json=body).json()["id"]
        job = c.post("/api/v1/analyze/workspace", params={"project_id": pid}).json()["job_id"]
        deadline = time.monotonic() + 30
        while (state := c.get(f"/api/v1/analyze/jobs/{job}").json())["status"] not in {
            "done",
            "failed",
        }:
            assert time.monotonic() < deadline, state
            time.sleep(0.05)
        assert state["status"] == "done", state
        yield c, pid, root


def _by_label(graph):
    return {n["label"].split(".")[-1]: n for n in graph["nodes"]}


def test_graph_edges_and_risk_come_from_the_code(real):
    c, pid, _ = real
    graph = c.get(f"/api/v1/graph/{pid}").json()
    nodes = _by_label(graph)
    assert set(nodes) == {"helper", "handle", "entry", "find"}
    edges = {(e["source"], e["target"]) for e in graph["edges"]}
    assert edges == {
        (nodes["handle"]["id"], nodes["helper"]["id"]),
        (nodes["entry"]["id"], nodes["handle"]["id"]),
    }
    assert max(nodes.values(), key=lambda n: n["risk_score"])["id"] == nodes["find"]["id"]


def test_blast_radius_names_the_callers(real):
    c, pid, _ = real
    nodes = _by_label(c.get(f"/api/v1/graph/{pid}").json())
    r = c.post(
        "/api/v1/analyze/function",
        json={"project_id": pid, "function_id": nodes["helper"]["id"]},
    )
    assert r.status_code == 200, r.text
    hit = {b["function_id"] for b in r.json()["blast_radius"]}
    assert hit == {nodes["handle"]["id"], nodes["entry"]["id"]}


def test_edits_and_deletions_update_the_graph(real):
    c, pid, root = real
    (root / "core.py").write_text("def handle(x):\n    return x\n\n\ndef extra():\n    return 0\n")
    (root / "other.py").unlink()
    for name in ("core.py", "other.py"):
        r = c.post("/api/v1/analyze/file", json={"project_id": pid, "file_path": name})
        assert r.status_code == 200, r.text
    assert set(_by_label(c.get(f"/api/v1/graph/{pid}").json())) == {"handle", "extra", "find"}


def test_search_patches_and_runtime_answer_on_real_data(real):
    c, pid, _ = real
    assert c.get(f"/api/v1/graph/{pid}/runtime").json()["functions"] == []
    patches = c.post(f"/api/v1/patches/{pid}/generate", json={"file_path": "vuln.py"})
    assert patches.status_code == 200 and patches.json(), patches.text
    assert c.delete(f"/api/v1/projects/{pid}").status_code in {200, 204}
    assert c.get(f"/api/v1/graph/{pid}").status_code == 404


def test_a_restarted_server_answers_from_what_the_last_one_stored(real):
    """Graph persistence with the real worker: a new one knows nothing but the database."""
    from axiom.workers import analysis_worker

    c, pid, root = real
    before = c.get(f"/api/v1/graph/{pid}").json()
    c.portal.call(analysis_worker.get_worker().aclose)
    analysis_worker._worker = None
    after = c.get(f"/api/v1/graph/{pid}").json()

    def shape(graph):
        return (
            sorted((n["id"], n["risk_score"]) for n in graph["nodes"]),
            sorted((e["source"], e["target"]) for e in graph["edges"]),
        )

    assert shape(after) == shape(before)
    # and it edits on from there
    (root / "other.py").write_text(
        "from core import helper\n\n\ndef entry(v):\n    return helper(v)\n"
    )
    r = c.post("/api/v1/analyze/file", json={"project_id": pid, "file_path": "other.py"})
    assert r.status_code == 200, r.text
    graph = c.get(f"/api/v1/graph/{pid}").json()
    nodes = _by_label(graph)
    edges = {(e["source"], e["target"]) for e in graph["edges"]}
    assert (nodes["entry"]["id"], nodes["helper"]["id"]) in edges
    assert (nodes["entry"]["id"], nodes["handle"]["id"]) not in edges


def test_a_syntax_error_in_one_file_leaves_the_others_analysed(real):
    c, pid, root = real
    (root / "core.py").write_text("def handle(:\n")
    c.post("/api/v1/analyze/file", json={"project_id": pid, "file_path": "core.py"})
    labels = set(_by_label(c.get(f"/api/v1/graph/{pid}").json()))
    assert {"entry", "find"} <= labels
