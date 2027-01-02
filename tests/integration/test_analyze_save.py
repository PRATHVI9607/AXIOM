# POST /analyze/save: diagnostics for a saved file, and the writes it leaves for afterwards.
from __future__ import annotations

import uuid

import pytest

from axiom.services import graph_store, recorded_calls
from axiom.workers import analysis_worker
from axiom.workers.analysis_worker import AnalysisWorker, ProjectState
from tests.conftest import insert_project, write_files

FILES = {
    "lib.py": "def load(x):\n    return x\n\n\ndef other():\n    return 1\n",
    "app.py": "from lib import load\n\n\ndef main(x):\n    return load(x)\n",
}
EDITED = "def load(x):\n    return eval(x)\n\n\ndef other():\n    return 1\n"


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> AnalysisWorker:
    """The real worker, unlike the rest of the API tests."""
    real = AnalysisWorker()
    for mod in ("axiom.workers.analysis_worker", "axiom.api.analysis", "axiom.api.projects"):
        monkeypatch.setattr(f"{mod}.get_worker", lambda: real)
    return real


def test_save_answers_with_risk_and_blast_radius(client, auth_headers, make_project, project_dir):
    write_files(project_dir, FILES)
    pid = make_project(auth_headers)
    client.post(f"/api/v1/analyze/workspace?project_id={pid}", headers=auth_headers)
    (project_dir / "lib.py").write_text(EDITED)
    body = {"project_id": pid, "file_path": "lib.py", "version": 7}
    res = client.post("/api/v1/analyze/save", json=body, headers=auth_headers)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["version"] == 7 and not out["failed"] and out["graph_version"] == 2
    load, other = sorted(out["functions"], key=lambda f: f["start_line"])
    assert "eval_exec" in load["signals"] or load["signals"]
    assert (load["affected"], load["callers"]) == (1, ["main"])
    assert (other["affected"], other["callers"]) == (0, [])  # not edited: not computed


def test_recorded_calls_reach_the_blast_radius_and_the_save(
    client, auth_headers, make_project, project_dir, worker
):
    """`.axiom/calls.json` counts from the next request on, without a new analysis."""
    hidden = {"lib.py": FILES["lib.py"], "app.py": "def main(x):\n    return TABLE['load'](x)\n"}
    write_files(project_dir, hidden)
    pid = make_project(auth_headers)
    client.post(f"/api/v1/analyze/workspace?project_id={pid}", headers=auth_headers)
    functions = worker._states[pid].functions()
    target = next(f.id for f in functions if f.function_name == "load")

    def listed() -> list[str]:
        body = {"project_id": pid, "function_id": target}
        res = client.post("/api/v1/analyze/function", json=body, headers=auth_headers)
        assert res.status_code == 200, res.text
        return [r["function_name"] for r in res.json()["blast_radius"]]

    assert listed() == []
    names = [["lib.py:1", [1], True], ["app.py:1", [1], True]]
    raw = {"tests": 1, "functions": names, "callers": [[1, 0]], "above": [[1, 0]]}
    (project_dir / ".axiom").mkdir()
    text = recorded_calls.merge([raw], functions, str(project_dir.resolve()))
    (project_dir / recorded_calls.NAME).write_text(text)
    assert listed() == ["main"]
    (project_dir / "lib.py").write_text(EDITED)
    body = {"project_id": pid, "file_path": "lib.py", "version": 1}
    out = client.post("/api/v1/analyze/save", json=body, headers=auth_headers).json()
    edited = next(f for f in out["functions"] if f["label"] == "load")
    assert (edited["affected"], edited["callers"]) == (1, ["main"])
    (project_dir / recorded_calls.NAME).write_text("{}")
    assert listed() == []


@pytest.mark.parametrize(
    ("patch", "status"),
    [({"version": -1}, 422), ({"version": None}, 422), ({"file_path": "../x.py"}, 400)],
)
def test_save_rejects_bad_input(client, auth_headers, make_project, patch, status):
    pid = make_project(auth_headers)
    body = {"project_id": pid, "file_path": "app.py", "version": 1, **patch}
    res = client.post("/api/v1/analyze/save", json=body, headers=auth_headers)
    assert res.status_code == status, res.text


def test_save_needs_a_token(client):
    body = {"project_id": "p", "file_path": "app.py", "version": 1}
    assert client.post("/api/v1/analyze/save", json=body).status_code == 401


async def _scanned(tmp_path) -> tuple[AnalysisWorker, str]:
    pid = f"sv-{uuid.uuid4().hex[:8]}"
    await insert_project(pid)
    write_files(tmp_path, FILES)
    worker = AnalysisWorker()
    paths = [str(tmp_path / name) for name in FILES]
    await worker.analyze_paths(pid, paths, root=str(tmp_path), full=True)
    return worker, pid


async def _stored(pid: str) -> ProjectState:
    state = await graph_store.load(pid, strict=True)
    assert state is not None
    return ProjectState.from_dict(state)


def _dump(st: ProjectState) -> dict:
    return st.to_dict()


async def test_a_save_is_written_after_the_reply(tmp_path, monkeypatch):
    monkeypatch.setattr(analysis_worker, "PERSIST_DELAY", 3600.0)
    worker, pid = await _scanned(tmp_path)
    lib = str(tmp_path / "lib.py")
    for text in (EDITED, EDITED + "\n\ndef extra():\n    return load(1)\n"):
        (tmp_path / "lib.py").write_text(text)
        _, version = await worker.analyze_save(pid, lib, str(tmp_path))
        assert (await _stored(pid)).version < version
        await worker.flush(pid)
        live = worker._states[pid]
        assert _dump(await _stored(pid)) == _dump(live)  # unchanged files from their fragments
        await worker.aclose()


async def test_shutdown_writes_pending_saves(tmp_path, monkeypatch):
    monkeypatch.setattr(analysis_worker, "PERSIST_DELAY", 3600.0)
    worker, pid = await _scanned(tmp_path)
    (tmp_path / "lib.py").write_text(EDITED)
    _, version = await worker.analyze_save(pid, str(tmp_path / "lib.py"), str(tmp_path))
    await worker.aclose()
    assert (await _stored(pid)).version == version


async def test_a_save_that_lost_to_another_writer_is_redone(tmp_path, monkeypatch):
    monkeypatch.setattr(analysis_worker, "PERSIST_DELAY", 3600.0)
    worker, pid = await _scanned(tmp_path)
    (tmp_path / "lib.py").write_text(EDITED)
    await worker.analyze_save(pid, str(tmp_path / "lib.py"), str(tmp_path))
    rival = AnalysisWorker()
    (tmp_path / "app.py").write_text(FILES["app.py"] + "\n\ndef late():\n    return 2\n")
    await rival.analyze_paths(pid, [str(tmp_path / "app.py")], root=str(tmp_path))
    await worker.flush(pid)
    await worker.aclose()
    labels = {n.label: n.features["signals"] for n in (await _stored(pid)).graph.nodes.values()}
    assert "late" in labels and labels["load"]  # both writers' edits
