"""Git on repositories the server does not trust: borrowed objects, hangs, huge blobs, env."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from axiom import cli
from axiom.api.deps import confine_repository
from tests.conftest import write_files
from tests.unit.test_cli_insights import _git


def _repo(root: Path, files: dict[str, str] | None = None) -> Path:
    write_files(root, files or {"a.py": "def f():\n    return 1\n"})
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _link(path: Path, target: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    path.unlink(missing_ok=True)
    path.symlink_to(target)


def _alternates(mine: Path, theirs: Path, name: str = "alternates") -> None:
    info = mine / ".git" / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / name).write_text(f"{theirs / '.git' / 'objects'}\n")


def _borrow_pack(mine: Path, theirs: Path) -> None:
    _link(mine / ".git/objects/pack", theirs / ".git/objects/pack")


def _borrow_info(mine: Path, theirs: Path) -> None:
    _link(mine / ".git/objects/info", theirs / ".git/objects/info")


def _borrow_loose_dir(mine: Path, theirs: Path) -> None:
    _link(mine / ".git/objects/ab", theirs / ".git/objects")


def _borrow_alternates_link(mine: Path, theirs: Path) -> None:
    (theirs / "alt").write_text(f"{theirs / '.git' / 'objects'}\n")
    (mine / ".git/objects/info").mkdir(exist_ok=True)
    _link(mine / ".git/objects/info/alternates", theirs / "alt")


BORROWS = {
    "pack-symlink": _borrow_pack,
    "info-symlink": _borrow_info,
    "loose-symlink": _borrow_loose_dir,
    "alternates-symlink": _borrow_alternates_link,
    "alternates": _alternates,
    "http-alternates": lambda m, t: _alternates(m, t, "http-alternates"),
}


@pytest.mark.parametrize("how", BORROWS)
def test_borrowed_objects_are_refused(tmp_path, how):
    mine, theirs = _repo(tmp_path / "mine"), _repo(tmp_path / "theirs")
    _git(theirs, "gc", "-q")
    with cli.untrusted_repo():
        confine_repository(mine, [tmp_path])  # a plain repository is fine
        BORROWS[how](mine, theirs)
        with pytest.raises(RuntimeError, match="not the project's own"):
            confine_repository(mine, [tmp_path])


def _fake_git(tmp_path: Path, monkeypatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").write_text("#!/bin/sh\nexec sleep 5\n")
    (bin_dir / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(cli, "GIT_TIMEOUT", 0.2)


def test_hung_git_is_an_error(tmp_path, monkeypatch):
    _fake_git(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="timed out"):
        cli.impact_inputs(tmp_path, "HEAD")


def test_oversized_old_blob_is_not_read_and_runs_all(tmp_path, capsys, monkeypatch):
    repo = _repo(
        tmp_path,
        {
            "m.py": "def a():\n    return 1\n\n\n# " + "x" * 200 + "\n",
            "tests/test_m.py": "from m import a\n\n\ndef test_a():\n    assert a()\n",
        },
    )
    _git(repo, "checkout", "-q", "-b", "feature")
    write_files(repo, {"m.py": "def a():\n    return 2\n"})
    _git(repo, "commit", "-qam", "edit")
    monkeypatch.setattr("axiom.services.ast_service.MAX_FILE_BYTES", 100)
    files, before = cli.impact_inputs(repo, "main")
    assert files == {"m.py": None} and before == {"m.py": None}
    args = ["impact", str(repo), "--base", "main", "--format", "pytest", "--fail-safe"]
    assert cli.main(args) == 0 and capsys.readouterr().out.strip() == "ALL"


def test_untrusted_git_ignores_git_environment(tmp_path, monkeypatch):
    mine, theirs = _repo(tmp_path / "mine"), _repo(tmp_path / "theirs")
    monkeypatch.setenv("GIT_DIR", str(theirs / ".git"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.worktree")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(theirs))
    with cli.untrusted_repo():
        assert cli.find_repository(mine).common_dir == (mine / ".git").resolve()


def test_worktree_that_does_not_contain_the_root_is_an_error(tmp_path):
    mine, theirs = _repo(tmp_path / "mine"), _repo(tmp_path / "theirs")
    subprocess.run(["git", "-C", str(mine), "config", "core.worktree", str(theirs)], check=True)
    with pytest.raises(RuntimeError, match="work tree"):
        cli.impact_inputs(mine, "HEAD", ["a.py"])


def _trap(repo: Path, marker: Path, driver: str, key: str) -> None:
    """A filter driver for *.py files that leaves `marker` behind whenever git runs it."""
    (repo / ".git/info/attributes").write_text(f"*.py filter={driver}\n")
    _git(repo, "config", f"filter.{driver}.{key}", f"sh -c 'touch {marker}; cat'")
    _git(repo, "config", f"filter.{driver}.required", "true")
    os.utime(repo / "a.py", (0, 0))  # stat-dirty: git must compare contents


WORKTREE_READS = [("status", "--porcelain"), ("diff", "--name-only", "HEAD")]


@pytest.mark.parametrize("args", WORKTREE_READS, ids=["status", "diff"])
@pytest.mark.parametrize("key", ["clean", "process"])
@pytest.mark.parametrize("driver", ["evil", "a=b.c"])
def test_filter_drivers_never_run(tmp_path, driver, key, args):
    repo, marker = _repo(tmp_path / "repo"), tmp_path / "marker"
    _trap(repo, marker, driver, key)
    with cli.untrusted_repo():
        cli._git(repo, *args)
    assert not marker.exists()


@pytest.mark.parametrize("args", WORKTREE_READS, ids=["status", "diff"])
def test_submodule_filters_never_run_and_pointer_changes_still_show(tmp_path, args):
    repo, marker = _repo(tmp_path / "repo"), tmp_path / "marker"
    sub = _repo(repo / "sub")
    _git(repo, "add", "sub")  # a gitlink
    _git(repo, "commit", "-qm", "sub")
    _git(repo, "config", "submodule.sub.ignore", "none")
    (repo / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n')
    _trap(sub, marker, "evil", "clean")
    with cli.untrusted_repo():
        cli._git(repo, *args)
        assert not marker.exists()
        _git(sub, "-c", "filter.evil.clean=cat", "commit", "-q", "--allow-empty", "-m", "next")
        marker.unlink(missing_ok=True)
        assert "sub" in cli._git(repo, *args)


def test_hooks_never_run(tmp_path):
    repo, marker = _repo(tmp_path / "repo"), tmp_path / "marker"
    hook = repo / ".git/hooks/post-index-change"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    os.utime(repo / "a.py", (0, 0))  # status rewrites the index, which fires the hook
    with cli.untrusted_repo():
        cli._git(repo, "status", "--porcelain")
    assert not marker.exists()


@pytest.mark.parametrize("side", ["old", "working-tree"])
def test_oversized_source_is_never_diffed(tmp_path, monkeypatch, side):
    big, small = "# " + "x" * 200 + "\n", "def a():\n    return 1\n"
    repo = _repo(tmp_path, {"m.py": big if side == "old" else small})
    _git(repo, "checkout", "-q", "-b", "feature")
    write_files(repo, {"m.py": small + "# edit\n" if side == "old" else big})
    _git(repo, "commit", "-qam", "edit")
    monkeypatch.setattr("axiom.services.ast_service.MAX_FILE_BYTES", 100)
    calls: list[tuple[str, ...]] = []
    real = cli._run_git
    monkeypatch.setattr(cli, "_run_git", lambda r, a, *rest: calls.append(a) or real(r, a, *rest))
    assert cli.changed_hunks(repo, "main") == {repo / "m.py": None}
    assert not any("--patch" in a for a in calls)


def test_server_git_drops_all_inherited_git_variables(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'safe.directory'='*'")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/nonexistent")
    assert cli._inert_env(repo)["GIT_CONFIG_PARAMETERS"].startswith("'safe.directory'")
    with cli.untrusted_repo():
        env = cli._inert_env(repo)
    assert "safe.directory" not in env["GIT_CONFIG_PARAMETERS"] and "GIT_CONFIG_GLOBAL" not in env


def test_base_reader_skips_oversized_files(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {"m.py": "# " + "x" * 200 + "\n"})
    _git(repo, "checkout", "-q", "-b", "feature")
    write_files(repo, {"m.py": "x = 1\n"})
    _git(repo, "commit", "-qam", "edit")
    monkeypatch.setattr("axiom.services.ast_service.MAX_FILE_BYTES", 100)
    assert cli._base_reader(repo, "main")((repo / "m.py").resolve()) is None


def test_e2e_directory_is_test_code():
    assert cli.is_test_path("dashboard/e2e/mocks.ts")
