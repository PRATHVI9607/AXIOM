"""Source file discovery: .gitignore, nested repositories and submodules."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from axiom import cli
from axiom.services.ast_service import collect_source_files


def _git(root: Path, *args: str) -> None:
    ident = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "protocol.file.allow=always"]
    subprocess.run(["git", "-C", str(root), *ident, *args], check=True, capture_output=True)


def _write(root: Path, *names: str) -> None:
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def f():\n    pass\n")


def _repo(root: Path, *names: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _write(root, *names)
    return root


def _found(root: Path) -> list[str]:
    return [Path(f).relative_to(root).as_posix() for f in collect_source_files(str(root))]


def test_honours_every_git_ignore_source(tmp_path: Path) -> None:
    repo = _repo(
        tmp_path / "r",
        "a.py",
        "gen/x.py",
        "sub/y.py",
        "sub/local.py",
        "info.py",
        "global.py",
        "forced.py",
        "vendor/v.py",
    )
    (repo / ".gitignore").write_text("gen/\nforced.py\n")
    (repo / "sub/.gitignore").write_text("local.py\n")
    (repo / ".git/info/exclude").write_text("info.py\n")
    (tmp_path / "excludes").write_text("global.py\n")
    _git(repo, "config", "core.excludesFile", str(tmp_path / "excludes"))
    _git(repo, "add", "-f", "forced.py", "vendor/v.py")  # tracked: never ignored

    assert _found(repo) == ["a.py", "forced.py", "sub/y.py"]


def test_awkward_names_and_symlinks(tmp_path: Path) -> None:
    odd = [os.fsdecode(b"bad\xff.py"), "new\nline.py", " sp ace .py", "UP.PY"]
    repo = _repo(tmp_path / "r", "keep.py", *odd, *(f"ig/{n}" for n in odd))
    _write(tmp_path, "outside.py")
    (repo / "link.py").symlink_to(tmp_path / "outside.py")
    (repo / ".gitignore").write_text("ig/\n")

    assert _found(repo) == sorted(["keep.py", *odd])


@pytest.mark.parametrize("git", [True, False])
def test_nested_repositories_are_pruned_unless_root(tmp_path: Path, git: bool) -> None:
    root = tmp_path / "r"
    _write(root, "a.py", "dep/b.py", "wt/c.py")
    if git:
        _git(root, "init", "-q")
        _git(root / "dep", "init", "-q")
    else:
        (root / "dep/.git").mkdir()
    (root / "wt/.git").write_text("gitdir: /nowhere\n")  # worktree / submodule style

    assert _found(root) == ["a.py"]
    if git:
        assert _found(root / "dep") == ["b.py"]


def test_submodules_are_not_descended(tmp_path: Path) -> None:
    lib = _repo(tmp_path / "lib", "m.py")
    _git(lib, "add", "-A")
    _git(lib, "commit", "-qm", "m")
    repo = _repo(tmp_path / "r", "a.py")
    _git(repo, "submodule", "add", "-q", str(lib), "chart.js")

    assert _found(repo) == ["a.py"]
    (repo / "chart.js/.git").unlink()  # gitlink whose checkout lost its .git
    assert _found(repo) == ["a.py"]
    assert _found(lib) == ["m.py"]


@pytest.mark.parametrize("rule", ["out2/\n", "out2/*\n", "*\n"])
def test_root_inside_an_ignored_directory_is_still_analysed(tmp_path: Path, rule: str) -> None:
    repo = _repo(tmp_path / "r", "out2/app/a.py", "out2/app/deep/b.py")
    (repo / ".gitignore").write_text(rule)

    assert _found(repo / "out2") == ["app/a.py", "app/deep/b.py"]
    assert _found(repo / "out2/app") == ["a.py", "deep/b.py"]


def test_subdirectory_root_honours_parent_ignores(tmp_path: Path) -> None:
    repo = _repo(tmp_path / "r", "pkg/a.py", "pkg/skip.py", "pkg/gen/g.py")
    (repo / ".gitignore").write_text("skip.py\ngen/\n")

    assert _found(repo / "pkg") == ["a.py"]


@pytest.mark.parametrize(
    "error", ["git is not available: nope", "git ls-files timed out after 60s"]
)
def test_git_failure_falls_back_to_the_walk_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: str
) -> None:
    repo = _repo(tmp_path / "r", "a.py", "gen/x.py")
    (repo / ".gitignore").write_text("gen/\n")

    def boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError(error)

    monkeypatch.setattr(cli, "_run_git", boom)
    with caplog.at_level(logging.WARNING):
        assert _found(repo) == ["a.py", "gen/x.py"]
    assert error in caplog.text


def test_git_timeout_is_reported_as_runtime_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(cli.subprocess, "run", slow)
    with pytest.raises(RuntimeError, match="timed out"):
        cli._git(tmp_path, "status", env={"A": "b"}, timeout=1)
