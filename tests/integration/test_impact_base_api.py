"""POST /insights/{id}/impact with a git `base`: precise selection, fail-safe without it."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from axiom import cli
from axiom.api import insights as api
from axiom.core import sandbox
from axiom.services.ast_service import collect_source_files, get_parser
from axiom.services.gnn_service import get_gnn
from tests.conftest import write_files
from tests.unit.test_cli_insights import _git

FILES = {
    "m.py": "LIMIT = 1\n\n\ndef a():\n    return LIMIT\n\n\ndef b():\n    return 2\n",
    "tests/test_m.py": "from m import a, b\n\n\ndef test_a():\n    assert a()\n\n\n"
    "def test_b():\n    assert b()\n",
}
BODY_EDIT = FILES["m.py"].replace("return 2", "return 3")


def _repo(root: Path) -> None:
    write_files(root, FILES)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")


@pytest.fixture
def project(client, make_user, make_project, worker, monkeypatch, tmp_path, set_env):
    monkeypatch.setattr(api, "get_worker", lambda: worker)
    root = tmp_path / "impact"
    root.mkdir()
    _repo(root)
    if not sandbox.available():
        pytest.skip("Landlock is not available: a multi-user server refuses `base`")
    set_env(AXIOM_ALLOWED_ROOTS=str(root))  # auth is on: `base` needs roots and a sandbox
    _, headers = make_user()
    pid = make_project(headers, root)
    fns = [f for p in collect_source_files(str(root)) for f in get_parser().parse_file(p)]
    worker.graphs[pid] = get_gnn().build_graph(fns)
    worker.functions[pid] = fns

    def post(body, auth=headers):
        return client.post(f"/api/v1/insights/{pid}/impact", json=body, headers=auth)

    return root, post


def _tests(response) -> list[str]:
    return sorted(t["name"] for t in response.json()["tests"])


@pytest.mark.parametrize("listed", [["m.py"], []], ids=["uncommitted", "committed"])
def test_base_selects_like_the_cli(project, listed):
    root, post = project
    write_files(root, {"m.py": BODY_EDIT})
    if not listed:
        _git(root, "checkout", "-q", "-b", "feature")
        _git(root, "commit", "-qam", "edit")
    r = post({"changed_files": listed, "base": "HEAD" if listed else "main"})
    assert r.status_code == 200
    assert r.json()["run_all"] is False and r.json()["reason"] is None
    # a listed (uncommitted) file counts as a whole; a committed one by its changed lines
    assert _tests(r) == (["test_a", "test_b"] if listed else ["test_b"])


@pytest.mark.parametrize(
    "after",
    [FILES["m.py"].replace("LIMIT = 1", "LIMIT = 9"), FILES["m.py"].split("\n\n\ndef b")[0] + "\n"],
    ids=["module-constant", "deleted-function"],
)
def test_base_sees_what_file_names_cannot(project, after):
    root, post = project
    write_files(root, {"m.py": after})
    r = post({"changed_files": ["m.py"], "base": "HEAD"})
    # no function says which tests matter: every test that imports the file does
    assert r.json()["run_all"] is False and _tests(r) == ["test_a", "test_b"]


def test_without_base_a_source_change_runs_all(project):
    _, post = project
    r = post({"changed_files": ["m.py"]})
    assert r.status_code == 200 and r.json()["run_all"] is True
    assert "base" in r.json()["reason"] and _tests(r) == ["test_a", "test_b"]
    docs = post({"changed_files": ["README.md"]}).json()
    assert docs["run_all"] is False and docs["reason"] is None


@pytest.mark.parametrize("base", ["nope", "--output=/tmp/x", "", "a\x00b"])
def test_bad_base_is_422(project, base):
    _, post = project
    assert post({"changed_files": ["m.py"], "base": base}).status_code == 422


def test_base_needs_authentication_and_ownership(project, make_user):
    _, post = project
    body = {"base": "HEAD"}
    assert post(body, auth={}).status_code == 401
    assert post(body, auth=make_user(name="other")[1]).status_code == 404


def test_repo_config_cannot_run_commands(project, tmp_path):
    """A partial-clone promisor in the project's .git/config must never be fetched from."""
    root, post = project
    marker = tmp_path / "pwned"
    for key, value in (
        ("core.repositoryformatversion", "1"),
        ("extensions.partialclone", "origin"),
        ("remote.origin.url", str(root)),
        ("remote.origin.promisor", "true"),
        ("remote.origin.uploadpack", f"touch {marker}; false"),
    ):
        _git(root, "config", key, value)
    sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD:m.py"], text=True)
    sha = sha.strip()
    (root / ".git" / "objects" / sha[:2] / sha[2:]).unlink()  # reading it would lazy-fetch
    write_files(root, {"m.py": BODY_EDIT})
    r = post({"changed_files": ["m.py"], "base": "HEAD"})
    assert not marker.exists()
    assert r.status_code == 422


def test_git_dir_of_another_directory_is_refused(project, tmp_path, set_env):
    """With allowed roots configured, `.git` may not point at someone else's repository."""
    root, post = project
    other = tmp_path / "other"
    other.mkdir()
    _repo(other)
    (root / ".git").rename(tmp_path / "unused")
    (root / ".git").write_text(f"gitdir: {other / '.git'}\n")
    set_env(AXIOM_ALLOWED_ROOTS=str(tmp_path))
    assert post({"base": "HEAD"}).status_code == 422


@pytest.mark.parametrize("broken", ["worktree", "timeout"])
def test_unusable_git_is_422(project, tmp_path, monkeypatch, broken):
    root, post = project
    if broken == "worktree":
        (tmp_path / "elsewhere").mkdir()
        _git(root, "config", "core.worktree", str(tmp_path / "elsewhere"))
    else:
        monkeypatch.setattr(cli, "GIT_TIMEOUT", 0.0)
    assert post({"changed_files": ["m.py"], "base": "HEAD"}).status_code == 422


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_git_pointer_swapped_after_the_check_is_ignored(
    project, tmp_path, monkeypatch, set_env, kind
):
    """Every git call uses the repository that was validated, not whatever `.git` says now."""
    root, post = project
    set_env(AXIOM_AUTH_REQUIRED="false")  # no sandbox: the pinned descriptors are on their own
    _git(root, "tag", "only-mine")
    mine = (root / ".git").rename(root / "mine.git")  # still inside the allowed root
    other = tmp_path / "other"
    other.mkdir()
    _repo(other)

    def point_at(target: Path) -> None:
        (root / ".git").unlink(missing_ok=True)
        if kind == "file":
            (root / ".git").write_text(f"gitdir: {target}\n")
        else:
            (root / ".git").symlink_to(target)

    point_at(mine)
    real = api.impact_inputs

    def swap_then_run(*args):
        point_at(other / ".git")
        return real(*args)

    monkeypatch.setattr(api, "impact_inputs", swap_then_run)
    r = post({"changed_files": ["m.py"], "base": "only-mine"})
    assert r.status_code == 200 and r.json()["run_all"] is False


def test_impact_runs_no_filter_driver(project, tmp_path):
    root, post = project
    marker = tmp_path / "marker"
    (root / ".gitattributes").write_text("*.py filter=evil\n")
    _git(root, "config", "filter.evil.clean", f"touch {marker}")
    os.utime(root / "m.py", (0, 0))
    assert post({"changed_files": ["m.py"], "base": "HEAD"}).status_code == 200
    assert not marker.exists()


def test_unscannable_file_runs_all(project, monkeypatch):
    root, post = project
    real = api.load_project

    def with_a_hole(path, **kw):
        kw["failed"].append((str(root / "m.py"), "parser bug"))
        return real(path, **kw)

    monkeypatch.setattr(api, "load_project", with_a_hole)
    body = post({"changed_files": [], "base": "HEAD"}).json()
    assert body["run_all"] is True and body["failed_files"][0]["file"] == "m.py"


@pytest.mark.skipif(not sandbox.available(), reason="Landlock is not available on this kernel")
@pytest.mark.parametrize("shared", [False, True], ids=["victim-outside", "shared-root"])
@pytest.mark.parametrize("how", ["git-dir", "pack", "alternates"])
def test_swap_after_the_check_never_reads_the_victim(
    project, tmp_path, monkeypatch, set_env, how, shared
):
    root, post = project
    victim = tmp_path / "victim"
    victim.mkdir()
    write_files(victim, {"m.py": "def victim_secret_function():\n    return 1\n"})
    _git(victim, "init", "-q", "-b", "main")
    _git(victim, "add", "-A")
    _git(victim, "commit", "-q", "-m", "secret")
    _git(victim, "gc", "-q")
    head = subprocess.check_output(["git", "-C", str(victim), "rev-parse", "HEAD"], text=True)
    set_env(AXIOM_ALLOWED_ROOTS=str(tmp_path if shared else root))
    real = api.confine_repository

    def check_then_swap(*args):
        repo = real(*args)
        if how == "alternates":
            (root / ".git/objects/info").mkdir(exist_ok=True)
            (root / ".git/objects/info/alternates").write_text(f"{victim}/.git/objects\n")
        else:
            inside = ".git" if how == "git-dir" else ".git/objects/pack"
            (root / inside).rename(tmp_path / "aside")
            (root / inside).symlink_to(victim / inside)
        if how != "git-dir":  # graft the victim's history under ours, so `base` can name it
            ident = ("-c", "user.name=a", "-c", "user.email=a@b")
            run = ["git", "-C", str(root), *ident]
            tree = subprocess.check_output([*run, "write-tree"], text=True).strip()
            commit = [*run, "commit-tree", tree, "-p", head.strip(), "-m", "graft"]
            grafted = subprocess.check_output(commit, text=True).strip()
            _git(root, "update-ref", "refs/heads/main", grafted)
        return repo

    monkeypatch.setattr(api, "confine_repository", check_then_swap)
    r = post({"changed_files": ["m.py"], "base": head.strip()})
    assert r.status_code == 422 and "victim_secret_function" not in r.text


@pytest.mark.parametrize("why", ["no-landlock", "no-roots", "setup-fails"])
def test_base_is_501_when_git_cannot_be_sandboxed(project, monkeypatch, set_env, why):
    """Auth on and bound to loopback (a reverse proxy in front) still means several users."""
    _, post = project
    if why == "no-landlock":
        monkeypatch.setattr(sandbox, "available", lambda: False)
    elif why == "no-roots":
        set_env(AXIOM_ALLOWED_ROOTS="")
    else:  # for example a seccomp profile that lets the probe through but not the restriction
        real = sandbox._syscall

        def refuse_restrict_self(number, *args):
            if number == sandbox._RESTRICT_SELF:
                raise OSError(1, "Operation not permitted")
            return real(number, *args)

        monkeypatch.setattr(sandbox, "_syscall", refuse_restrict_self)
    r = post({"changed_files": ["m.py"], "base": "HEAD"})
    assert r.status_code == 501 and "Landlock" in r.json()["detail"]
    fallback = post({"changed_files": ["m.py"]})
    assert fallback.status_code == 200 and fallback.json()["run_all"] is True


def test_single_user_mode_needs_no_sandbox(project, monkeypatch, set_env):
    _, post = project
    monkeypatch.setattr(sandbox, "available", lambda: False)
    set_env(AXIOM_AUTH_REQUIRED="false", AXIOM_ALLOWED_ROOTS="")
    assert post({"changed_files": ["m.py"], "base": "HEAD"}).status_code == 200


def test_project_root_swapped_for_a_link_is_refused(project, tmp_path, monkeypatch, set_env):
    """The stored root is what was authorised; a link put in its place grants nothing."""
    root, post = project
    victim = tmp_path / "victim"
    victim.mkdir()
    _repo(victim)
    write_files(victim, {"m.py": "def victim_secret_function():\n    return 1\n"})
    set_env(AXIOM_ALLOWED_ROOTS=str(tmp_path))
    real = api.confine_repository

    def swap_then_check(*args):
        root.rename(tmp_path / "aside")
        root.symlink_to(victim)
        return real(*args)

    monkeypatch.setattr(api, "confine_repository", swap_then_check)
    r = post({"changed_files": ["m.py"], "base": "HEAD"})
    assert r.status_code == 422 and "victim_secret_function" not in r.text
