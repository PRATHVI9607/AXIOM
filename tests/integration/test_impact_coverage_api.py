"""POST /insights/{id}/impact with `coverage`."""

from __future__ import annotations

import shutil
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from axiom.api import insights as api
from axiom.core import safe_open, sandbox
from axiom.services import coverage_select as cov
from tests.coverage_repo import make_repo
from tests.unit.test_cli_insights import _git

DISPATCH = "test_m.py::test_dispatch"
BODY = {"base": "main", "coverage": True}


@pytest.fixture
def project(client, make_user, make_project, worker, monkeypatch, tmp_path, set_env):
    monkeypatch.setattr(api, "get_worker", lambda: worker)
    if not sandbox.available():
        pytest.skip("Landlock is not available: a multi-user server refuses `base`")
    root = tmp_path / "covered"
    root.mkdir()
    make_repo(root)
    _git(root, "checkout", "-q", "-b", "feature")
    (root / "m.py").write_text((root / "m.py").read_text().replace("x * 2", "x * 3"))
    _git(root, "commit", "-qam", "edit")
    set_env(AXIOM_ALLOWED_ROOTS=str(root))
    _, headers = make_user()
    pid = make_project(headers, root)

    def post(body, auth=headers):
        return client.post(f"/api/v1/insights/{pid}/impact", json=body, headers=auth)

    return root, post


def test_coverage_is_parsed_inside_the_sandbox(project, monkeypatch, tmp_path):
    _, post = project
    outside = tmp_path / "outside"
    outside.write_text("x")
    seen: list[tuple[str, bool]] = []
    load = cov.load

    def spy(data: bytes, sidecar: bytes) -> cov.Recorded:
        try:
            outside.read_text()
            denied = False
        except PermissionError:
            denied = True
        seen.append((threading.current_thread().name, denied))
        return load(data, sidecar)

    monkeypatch.setattr(cov, "load", spy)
    r = post(BODY)
    assert r.status_code == 200 and seen == [("axiom-sandbox", True)]
    body = r.json()
    assert body["coverage"] == {"used": True, "reason": None} and body["run_all"] is True
    assert [(t["node_id"], t["sources"]) for t in body["tests"]] == [(DISPATCH, ["coverage"])]


def test_oversized_data_says_so(project, monkeypatch):
    _, post = project
    monkeypatch.setattr(cov, "MAX_DATA_BYTES", 10)
    body = post(BODY).json()
    assert body["coverage"] == {"used": False, "reason": "coverage file too large"}


def test_without_coverage_the_static_selection_is_unchanged(project):
    _, post = project
    body = post({"base": "main"}).json()
    assert body["run_all"] is True and body["coverage"] == {"used": False, "reason": None}


def test_coverage_needs_base(client, make_user, make_project, worker, monkeypatch, project_dir):
    monkeypatch.setattr(api, "get_worker", lambda: worker)
    _, headers = make_user()
    pid = make_project(headers)
    worker.graphs[pid], worker.functions[pid] = api.IntentGraph(), []
    r = client.post(f"/api/v1/insights/{pid}/impact", json={"coverage": True}, headers=headers)
    assert "needs `base`" in r.json()["coverage"]["reason"]


def test_auth_bad_input_and_foreign_project(project, make_user):
    _, post = project
    assert post(BODY, auth={}).status_code == 401
    assert post({"base": "main", "coverage": "sometimes"}).status_code == 422
    _, stranger = make_user()
    assert post(BODY, auth=stranger).status_code == 404


def test_data_swapped_for_a_link_during_the_request_is_never_read(project, monkeypatch, tmp_path):
    """The link appears after the request passed every check, just before the read."""
    root, post = project
    victim = tmp_path / "victim"
    shutil.copy(root / ".coverage", victim)  # valid data: reading it would be used
    read = safe_open.ProjectDir.read
    swapped: list[str] = []

    def swap() -> None:
        (root / ".coverage").unlink()
        (root / ".coverage").symlink_to(victim)
        swapped.append(".coverage")

    # the request thread may write nothing: the swap comes from a thread started outside it
    with ThreadPoolExecutor(1) as attacker:
        attacker.submit(int).result()

        def swap_then_read(self: safe_open.ProjectDir, rel: str, max_bytes: int) -> bytes:
            if rel == ".coverage":
                attacker.submit(swap).result()
            return read(self, rel, max_bytes)

        monkeypatch.setattr(safe_open.ProjectDir, "read", swap_then_read)
        body = post(BODY).json()
    assert swapped == [".coverage"]
    assert body["coverage"]["used"] is False and body["tests"] == []
    assert "victim" not in body["coverage"]["reason"]


def test_a_request_without_a_free_slot_gets_the_static_selection(project, monkeypatch):
    _, post = project
    monkeypatch.setattr(cov, "LOAD_WAIT_SECONDS", 0.05)
    loaded: list[int] = []
    load = cov.load
    monkeypatch.setattr(cov, "load", lambda d, s: (loaded.append(1), load(d, s))[1])
    with cov.slot() as one, cov.slot() as two:
        assert one and two
        r = post(BODY)
    assert r.status_code == 200 and not loaded
    assert r.json()["coverage"] == {"used": False, "reason": "coverage busy"}
    assert r.json()["run_all"] is True
    assert post(BODY).json()["coverage"]["used"] is True  # places are given back


def test_the_slot_is_held_until_the_data_has_been_used(project, monkeypatch):
    _, post = project
    monkeypatch.setattr(cov, "LOAD_WAIT_SECONDS", 0.05)
    free_during_use: list[tuple[bool, bool]] = []
    apply = cov.apply

    def spy(*args, **kwargs):
        with cov.slot() as one, cov.slot() as two:
            free_during_use.append((one, two))
        return apply(*args, **kwargs)

    monkeypatch.setattr(cov, "apply", spy)
    assert post(BODY).json()["coverage"]["used"] is True
    assert free_during_use == [(True, False)]


def test_fast_mode_and_a_bad_mode(project):
    _, post = project
    body = post({**BODY, "mode": "fast"}).json()
    assert body["mode"] == "fast" and body["mode_note"] == cov.FAST_NOTE
    assert body["run_all"] is False
    assert post(BODY).json()["mode"] == "safe"
    assert post({**BODY, "mode": "quick"}).status_code == 422
