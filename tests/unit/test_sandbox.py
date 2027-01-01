"""Landlock sandbox: a restricted thread and its subprocesses read only what was allowed."""

from __future__ import annotations

import os
import socket
import subprocess
from pathlib import Path

import pytest

from axiom import cli
from axiom.api.deps import confine_repository
from axiom.core import sandbox
from tests.unit.test_git_safety import _link, _repo

pytestmark = pytest.mark.skipif(
    not sandbox.available(), reason="Landlock is not available on this kernel"
)


@pytest.fixture
def tree(tmp_path):
    for name in ("mine", "theirs"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "f.txt").write_text(name)
    return tmp_path / "mine", tmp_path / "theirs"


def test_thread_and_children_are_confined(tree):
    mine, theirs = tree
    (mine / "link").symlink_to(theirs / "f.txt")

    def probe() -> str:
        for path in (theirs / "f.txt", mine / "link"):
            with pytest.raises(PermissionError):
                path.read_text()
        with pytest.raises(PermissionError):
            (mine / "new").write_text("x")
        child = subprocess.run(["cat", str(theirs / "f.txt")], capture_output=True)
        assert child.returncode != 0 and child.stdout == b""
        return (mine / "f.txt").read_text()

    assert sandbox.run_sandboxed(probe, [mine]) == "mine"
    assert (theirs / "f.txt").read_text() == "theirs"  # the caller is not restricted
    (mine / "new").write_text("x")


def test_errors_reach_the_caller(tree):
    with pytest.raises(PermissionError):
        sandbox.run_sandboxed((tree[1] / "f.txt").read_text, [tree[0]])


def _swap_git_dir(mine: Path, theirs: Path) -> None:
    _link(mine / ".git", theirs / ".git")


def _swap_pack(mine: Path, theirs: Path) -> None:
    _link(mine / ".git/objects/pack", theirs / ".git/objects/pack")


def _add_alternates(mine: Path, theirs: Path) -> None:
    (mine / ".git/objects/info").mkdir(exist_ok=True)
    (mine / ".git/objects/info/alternates").write_text(f"{theirs / '.git/objects'}\n")


@pytest.mark.parametrize("pinned_first", [False, True], ids=["before-pin", "after-pin"])
@pytest.mark.parametrize("swap", [_swap_git_dir, _swap_pack, _add_alternates])
def test_swap_after_the_check_reads_nothing_of_the_victim(tmp_path, swap, pinned_first):
    mine = _repo(tmp_path / "u1" / "mine")
    theirs = _repo(tmp_path / "u2" / "theirs", {"secret.py": "KEY = 'victim'\n"})
    subprocess.run(["git", "-C", str(theirs), "gc", "-q"], check=True)
    blob = subprocess.check_output(
        ["git", "-C", str(theirs), "rev-parse", "HEAD:secret.py"], text=True
    ).strip()
    repo = confine_repository(mine, [tmp_path / "u1"])

    def read() -> str:
        return cli._git(mine, "cat-file", "blob", blob)

    def pinned() -> str:
        with cli.untrusted_repo(), cli.pinned_repo(repo):
            return read()

    if pinned_first:  # the swap lands while the descriptor is already held
        with cli.untrusted_repo(), cli.pinned_repo(repo):
            swap(mine, theirs)
            with pytest.raises(RuntimeError):
                sandbox.run_sandboxed(read, [tmp_path / "u1"])
    else:
        swap(mine, theirs)
        with pytest.raises(RuntimeError):
            sandbox.run_sandboxed(pinned, [tmp_path / "u1"])


def test_pinned_descriptor_survives_a_swapped_git_dir(tmp_path):
    mine = _repo(tmp_path / "mine")
    theirs = _repo(tmp_path / "theirs", {"secret.py": "x = 1\n"})
    head = cli._git(mine, "rev-parse", "HEAD")
    repo = confine_repository(mine, [tmp_path])
    with cli.untrusted_repo(), cli.pinned_repo(repo):
        (mine / ".git").rename(tmp_path / "moved")
        (mine / ".git").symlink_to(theirs / ".git")
        assert cli._git(mine, "rev-parse", "HEAD") == head


def test_git_works_inside_the_sandbox(tmp_path):
    mine = _repo(tmp_path / "mine")
    repo = confine_repository(mine, [tmp_path])

    def change() -> set[str]:
        with cli.untrusted_repo(), cli.pinned_repo(repo):
            return set(cli.impact_inputs(mine, "HEAD", ["a.py"])[0])

    assert sandbox.run_sandboxed(change, [mine]) == {"a.py"}


def test_git_dir_outside_the_allowed_roots_is_refused(tmp_path):
    root = tmp_path / "allowed" / "p"
    _repo(root)
    (root / ".git").rename(tmp_path / "gitdir")
    (root / ".git").write_text(f"gitdir: {tmp_path / 'gitdir'}\n")
    (tmp_path / "gitdir" / "commondir").write_text(f"{root / 'common'}\n")
    (tmp_path / "gitdir").joinpath("objects").rename(tmp_path / "keep")
    import shutil

    shutil.copytree(tmp_path / "gitdir", root / "common", ignore=lambda *_: {"commondir"})
    (tmp_path / "keep").rename(root / "common" / "objects")
    with pytest.raises(RuntimeError, match="not the project's own"):
        confine_repository(root, [tmp_path / "allowed"])


def test_work_tree_wider_than_the_repository_is_refused(tmp_path):
    """core.worktree may not widen what the sandbox grants to a shared parent."""
    mine = _repo(tmp_path / "shared" / "mine")
    subprocess.run(
        ["git", "-C", str(mine), "config", "core.worktree", str(mine.parent)], check=True
    )
    with pytest.raises(RuntimeError, match="not the project's own"):
        confine_repository(mine, [tmp_path / "shared"])


def test_read_path_replaced_by_a_link_is_refused(tree):
    mine, theirs = tree
    mine.rename(mine.parent / "aside")
    mine.symlink_to(theirs)
    with pytest.raises(sandbox.PathChanged):
        sandbox.run_sandboxed(lambda: "ran", [mine])


def _connect(address: str) -> None:
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(address)


@pytest.mark.parametrize("kind", ["path", "abstract"])
def test_unix_sockets_outside_are_unreachable(tree, kind, monkeypatch):
    mine, theirs = tree
    monkeypatch.chdir(theirs)  # sun_path holds 108 bytes: a relative name, whatever TMPDIR is
    address = "s" if kind == "path" else f"\0axiom-test-{theirs}"[:100]
    known = sandbox._rights().fs & (1 << 16) if kind == "path" else sandbox._rights().scoped & 1
    if not known:
        pytest.skip("this kernel's Landlock cannot restrict that kind of unix socket")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(address)
        server.listen(2)
        _connect(address)  # reachable without the sandbox
        with pytest.raises(PermissionError):
            sandbox.run_sandboxed(lambda: _connect(address), [mine])


def test_every_right_the_kernel_knows_is_denied():
    rights = sandbox._rights()
    for field, mask in zip(("fs", "net", "scoped"), rights, strict=True):
        for bit in range(64):
            assert sandbox._known(field, bit) == bool(mask >> bit & 1), (field, bit)


def test_descriptors_can_be_listed_but_no_proc_file_read():
    """Without the listing every child process closed all of RLIMIT_NOFILE one by one."""

    def probe() -> None:
        assert os.listdir("/proc/self/fd")
        with pytest.raises(PermissionError):
            Path("/proc/self/environ").read_bytes()

    sandbox.run_sandboxed(probe, [])
