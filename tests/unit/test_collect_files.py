"""Source file discovery: .gitignore, nested repositories and submodules."""

from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

import pytest

from axiom import cli
from axiom.services import ast_service
from axiom.services.ast_service import _submodules, collect_source_files


@pytest.fixture(autouse=True)
def _no_user_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)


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


def test_honours_the_repository_ignore_files_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    _git(repo, "config", "core.excludesFile", str(tmp_path / "excludes"))  # outside the root
    (tmp_path / "gitconfig").write_text(f"[core]\n\texcludesFile = {tmp_path / 'excludes'}\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    _git(repo, "add", "-f", "forced.py", "vendor/v.py")  # tracked: never ignored

    assert _found(repo) == ["a.py", "forced.py", "global.py", "sub/y.py"]


def test_awkward_names_and_symlinks(tmp_path: Path) -> None:
    odd = [os.fsdecode(b"bad\xff.py"), "new\nline.py", " sp ace .py", "UP.PY"]
    repo = _repo(tmp_path / "r", "keep.py", *odd, *(f"ig/{n}" for n in odd))
    _write(tmp_path, "outside.py")
    (repo / "link.py").symlink_to(tmp_path / "outside.py")
    (repo / ".gitignore").write_text("ig/\n")

    assert _found(repo) == sorted(["keep.py", *odd])


@pytest.mark.parametrize("git", [True, False])
def test_nested_repositories_are_pruned_inside_a_work_tree_unless_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, git: bool
) -> None:
    root = _repo(tmp_path / "r", "a.py", "dep/b.py", "wt/c.py")
    _git(root / "dep", "init", "-q")
    (root / "wt/.git").write_text("gitdir: /nowhere\n")  # worktree style
    if not git:
        _no_git(monkeypatch)

    assert _found(root) == ["a.py"]
    assert _found(root / "dep") == ["b.py"]


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "c")


def _superproject(tmp_path: Path) -> Path:
    """`r` with submodule `sp ace` that has its own submodule `deep`, both with ignore rules."""
    deep = _repo(tmp_path / "deep", "d.py")
    (deep / ".gitignore").write_text("dgen.py\n")
    _commit(deep)
    lib = _repo(tmp_path / "lib", "m.py")
    (lib / ".gitignore").write_text("gen.py\n")
    _git(lib, "submodule", "add", "-q", str(deep), "deep")
    _commit(lib)
    repo = _repo(tmp_path / "r", "a.py")
    _git(repo, "submodule", "add", "-q", str(lib), "sp ace")
    _git(repo, "submodule", "update", "-q", "--init", "--recursive")
    _commit(repo)
    _write(repo, "sp ace/gen.py", "sp ace/deep/dgen.py")
    return repo


def test_submodules_are_included_with_their_own_ignore_rules(tmp_path: Path) -> None:
    repo = _superproject(tmp_path)

    assert _found(repo) == ["a.py", "sp ace/deep/d.py", "sp ace/m.py"]
    assert _found(repo / "sp ace") == ["deep/d.py", "m.py"]


def test_submodules_survive_a_git_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _superproject(tmp_path)

    def boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("git is not available: nope")

    monkeypatch.setattr(cli, "_run_git", boom)

    assert {"sp ace/m.py", "sp ace/deep/d.py"} <= set(_found(repo))


def test_uninitialised_submodule_is_empty_and_silent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _superproject(tmp_path)
    _git(repo, "submodule", "deinit", "-q", "-f", "--all")

    with caplog.at_level(logging.WARNING):
        assert _found(repo) == ["a.py"]
    assert not caplog.text


def test_stray_clone_is_skipped_next_to_a_submodule(tmp_path: Path) -> None:
    repo = _superproject(tmp_path)
    _git(repo, "clone", "-q", str(tmp_path / "lib"), "stray")

    assert _found(repo) == ["a.py", "sp ace/deep/d.py", "sp ace/m.py"]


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


_TRICKY_GITMODULES = r"""# path = commented
; [submodule "no"]
[submodule "a"]
	path = plain # trailing
	url = x
[submodule "b\"]#"] path = "with # and ; inside"   ; trailing
[Submodule "c"]
	PATH = "  padded  "
[submodule "d"]
	path = q\"uo\\te
[submodule "e"]
	path = two  words   
[submodule "f"]
	path = con\
tinued
[submodule "g"]
	path = mi"x # ed"end#gone
[submodule.h]
	path = dotted
[other "i"]
	path = not-a-submodule
"""


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_fallback_gitmodules_reader_agrees_with_git(tmp_path: Path, newline: str) -> None:
    repo = _repo(tmp_path / "r")
    modules = repo / ".gitmodules"
    modules.write_bytes(_TRICKY_GITMODULES.replace("\n", newline).encode())
    out = subprocess.run(
        ["git", "config", "-z", "--file", str(modules), "--get-regexp", r"^submodule\..*\.path$"],
        check=True,
        capture_output=True,
    ).stdout.decode()

    expected = {entry.partition("\n")[2] for entry in out.split("\0") if entry}
    assert len(expected) == 8
    assert _submodules(repo) == expected


@pytest.mark.parametrize("git", [True, False])
def test_submodule_paths_need_not_be_normalised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, git: bool
) -> None:
    lib = _repo(tmp_path / "lib", "l.py")
    _commit(lib)
    repo = _repo(tmp_path / "r", "a.py")
    _git(repo, "submodule", "add", "-q", str(lib), "lib")
    modules = repo / ".gitmodules"
    modules.write_text(modules.read_text().replace("path = lib", "path = ./lib"))
    if not git:
        _no_git(monkeypatch)

    assert _found(repo) == ["a.py", "lib/l.py"]


def _no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> str:
        raise RuntimeError("git is not available: nope")

    monkeypatch.setattr(cli, "_run_git", boom)


@pytest.mark.parametrize("outer", ["plain directory", "ignored directory"])
def test_clones_under_a_directory_outside_any_work_tree_are_analysed(
    tmp_path: Path, outer: str
) -> None:
    root = tmp_path / "r" / "services"
    if outer == "ignored directory":
        (_repo(tmp_path / "r") / ".gitignore").write_text("services/\n")
    for name in ("svc1", "svc2"):
        clone = _repo(root / name, "m.py", "gen.py")
        (clone / ".gitignore").write_text("gen.py\n")
        _repo(clone / "stray", "s.py")

    assert _found(root) == ["svc1/m.py", "svc2/m.py"]


def _hanging_repo(tmp_path: Path) -> Path:
    """A repository whose config includes a FIFO, so every git command in it blocks."""
    repo = _repo(tmp_path / "r", "a.py")
    os.mkfifo(repo / "fifo")
    for n in range(5):
        _write(repo, f"s{n}/x.py")
        (repo / f"s{n}/.git").write_text("gitdir: ../.git\n")
    (repo / ".gitmodules").write_text(
        "".join(f'[submodule "s{n}"]\n\tpath = s{n}\n' for n in range(5))
    )
    _git(repo, "config", "include.path", "../fifo")
    return repo


def test_a_hanging_git_costs_one_timeout_for_the_whole_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _hanging_repo(tmp_path)
    monkeypatch.setattr(ast_service, "_GIT_TIMEOUT", 1.0)

    start = time.monotonic()
    assert len(_found(repo)) == 6  # nothing is hidden: the fallbacks apply
    assert time.monotonic() - start < 4  # one budget, not one per repo (7 s before)


def test_check_against_a_base_is_bounded_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _hanging_repo(tmp_path)
    monkeypatch.setattr(cli, "GIT_TIMEOUT", 1.0)

    with pytest.raises(RuntimeError, match="timed out"):
        cli.run_check(repo, "main", 5)


def test_ignored_paths_are_listed_only_below_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path / "r", "proj/a.py", "other/b.py")
    real = cli._run_git
    listed: list[tuple[Path, tuple[str, ...]]] = []

    def spy(root: Path, args: tuple[str, ...], *rest: object) -> str:
        if "--ignored" in args:
            listed.append((root, args[-2:]))
        return real(root, args, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "_run_git", spy)

    assert _found(repo / "proj") == ["a.py"]
    assert listed == [(repo / "proj", ("--", "."))]


def test_what_was_left_out_is_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo = _repo(tmp_path / "r", "a.py", "gen/x.py")
    (repo / ".gitignore").write_text("gen/\n")
    _repo(repo / "stray", "s.py")

    with caplog.at_level(logging.WARNING):
        assert _found(repo) == ["a.py"]
    assert "1 nested repositories and 1 git-ignored directories" in caplog.text
