"""POST /impact when the project is a directory of a larger checkout (shared root, monorepo)."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from axiom.api import insights as api
from axiom.core import sandbox
from axiom.services import ast_service, scan_cache
from tests.conftest import write_files
from tests.unit.test_cli_insights import _git

pytestmark = pytest.mark.skipif(
    not sandbox.available(), reason="Landlock is not available on this kernel"
)

ALICE = {
    "m.py": "def mine():\n    return 1\n",
    "tests/test_m.py": "from m import mine\n\n\ndef test_mine():\n    assert mine()\n",
}


@pytest.fixture
def checkout(client, make_user, make_project, worker, monkeypatch, tmp_path, set_env):
    """`srv` is the only allowed root and one git checkout; the project is `srv/alice`."""
    monkeypatch.setattr(api, "get_worker", lambda: worker)
    srv = tmp_path / "srv"
    write_files(srv / "alice", ALICE)
    write_files(srv / "bob", {"old.py": "def old():\n    return 1\n"})
    attributes = "*.py text eol=lf\n"
    write_files(
        srv, {"settings.toml": "x = 1\n", ".gitattributes": attributes, ".gitignore": "*~\n"}
    )
    _git(srv, "init", "-q", "-b", "main")
    _git(srv, "add", "-A")
    _git(srv, "commit", "-q", "-m", "init")
    write_files(srv / "bob", {"wip.py": "def bob_uncommitted_secret():\n    return 2\n"})
    set_env(AXIOM_ALLOWED_ROOTS=str(srv))
    _, headers = make_user()
    pid = make_project(headers, srv / "alice")

    def post(**body):
        r = client.post(f"/api/v1/insights/{pid}/impact", json=body, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()

    return srv, post


def _summary(body) -> tuple[list[str], list[str], bool]:
    return sorted(t["name"] for t in body["tests"]), body["unmapped_names"], body["run_all"]


def test_sandbox_grants_only_the_project_and_its_git_data(checkout, monkeypatch):
    srv, post = checkout
    granted: list[list[Path]] = []
    real = sandbox.run_sandboxed
    monkeypatch.setattr(
        sandbox,
        "run_sandboxed",
        lambda fn, read, files: granted.append([*read, *files]) or real(fn, read, files),
    )
    post(base="HEAD")
    rules = [srv / ".gitignore", srv / ".gitattributes"]
    assert granted == [[srv / "alice", srv / ".git", srv / ".git", *rules]]


def test_link_swapped_to_a_sibling_project_reads_nothing(checkout, monkeypatch):
    """A file is swapped for a link to a sibling between being listed and being parsed."""
    srv, post = checkout
    listed, swapped = threading.Event(), threading.Event()

    def attacker() -> None:  # started outside the sandbox, so it can still write
        listed.wait(30)
        (srv / "alice" / "m.py").unlink()
        (srv / "alice" / "m.py").symlink_to(srv / "bob" / "wip.py")
        swapped.set()

    real = scan_cache.scan_files

    def swap_then_scan(*args, **kw):
        listed.set()
        assert swapped.wait(30)
        return real(*args, **kw)

    monkeypatch.setattr(scan_cache, "scan_files", swap_then_scan)
    thread = threading.Thread(target=attacker)
    thread.start()
    body = post(changed_files=["m.py"], base="HEAD")
    thread.join()
    assert "bob_uncommitted_secret" not in str(body) and body["run_all"] is True


def test_results_do_not_depend_on_siblings(checkout):
    """Committed and uncommitted changes around the project, none of them readable."""
    srv, post = checkout
    _git(srv, "checkout", "-q", "-b", "feature")
    write_files(srv / "alice", {"m.py": "def mine():\n    return 2\n"})
    write_files(srv / "bob", {"old.py": "def old():\n    return 2\n"})
    _git(srv, "add", "alice", "bob/old.py")
    _git(srv, "commit", "-q", "-m", "edit both")
    write_files(srv / "bob", {"old.py": "def old():\n    return 3\n"})  # dirty
    os.utime(srv / "bob" / "old.py", (0, 0))
    os.utime(srv / "settings.toml", (0, 0))
    assert _summary(post(base="main")) == (["test_mine"], [], False)


def test_change_above_the_project_still_runs_all(checkout):
    srv, post = checkout
    _git(srv, "checkout", "-q", "-b", "feature")
    write_files(srv, {"settings.toml": "x = 2\n"})
    _git(srv, "commit", "-q", "-am", "config")
    assert _summary(post(base="main")) == ([], ["../settings.toml"], True)


def test_project_ignored_by_the_checkout(checkout):
    srv, post = checkout
    _git(srv, "rm", "-rq", "--cached", "alice")
    write_files(srv, {".gitignore": "alice/\n", ".git/info/exclude": "alice/\n"})
    _git(srv, "add", ".gitignore")
    _git(srv, "commit", "-q", "-m", "ignore alice")
    assert _summary(post(changed_files=["m.py"], base="HEAD")) == (["test_mine"], [], False)


def test_ignore_rules_above_the_project_apply_in_the_sandbox(checkout, monkeypatch):
    """The sandboxed run parses the files normal analysis would, and still reads no sibling."""
    srv, post = checkout
    write_files(srv, {".gitignore": "*~\ngen/\n"})
    write_files(srv / "alice", {"gen/out.py": "def generated():\n    return 1\n"})
    real = ast_service.collect_source_files
    normal = real(str(srv / "alice"), canonical_root=True)
    assert str(srv / "alice" / "gen" / "out.py") not in normal

    sandboxed: list[list[str]] = []
    refused: list[str] = []

    def record(root, *args, **kw):
        files = real(root, *args, **kw)
        sandboxed.append(files)
        try:
            (srv / "settings.toml").read_text()
        except PermissionError:
            refused.append("settings.toml")
        return files

    monkeypatch.setattr(ast_service, "collect_source_files", record)
    post(base="HEAD")
    assert sandboxed == [normal] and refused == ["settings.toml"]


def test_a_directory_in_place_of_an_ignore_file_is_not_opened_up(checkout):
    srv, _ = checkout
    (srv / ".gitignore").unlink()
    write_files(srv / ".gitignore", {"other.py": "x = 1\n"})
    with pytest.raises(sandbox.PathChanged):
        sandbox.run_sandboxed(lambda: None, [], files=[srv / ".gitignore"])
