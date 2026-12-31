"""POST /insights/{id}/impact with `coverage`."""

from __future__ import annotations

import shutil

import pytest

from axiom import cli
from axiom.api import insights as api
from axiom.core import sandbox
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
    cli.record_coverage(root, root / ".coverage")
    _git(root, "checkout", "-q", "-b", "feature")
    (root / "m.py").write_text((root / "m.py").read_text().replace("x * 2", "x * 3"))
    _git(root, "commit", "-qam", "edit")
    set_env(AXIOM_ALLOWED_ROOTS=str(root))
    _, headers = make_user()
    pid = make_project(headers, root)

    def post(body, auth=headers):
        return client.post(f"/api/v1/insights/{pid}/impact", json=body, headers=auth)

    return root, post


def test_coverage_selects_inside_the_sandbox(project):
    _, post = project
    r = post(BODY)
    assert r.status_code == 200
    body = r.json()
    assert body["coverage"] == {"used": True, "reason": None} and body["run_all"] is False
    assert [(t["node_id"], t["sources"]) for t in body["tests"]] == [(DISPATCH, ["coverage"])]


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


def test_coverage_link_out_of_the_root_is_never_read(project, tmp_path):
    root, post = project
    victim = tmp_path / "victim"
    victim.mkdir()
    for name in (".coverage", ".coverage-axiom.json"):
        shutil.move(root / name, victim / name)
        (root / name).symlink_to(victim / name)
    body = post(BODY).json()
    assert body["coverage"]["used"] is False and body["tests"] == []
    assert "victim" not in body["coverage"]["reason"]
