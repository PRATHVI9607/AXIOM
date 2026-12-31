"""Project-confined reads: symlink swaps, traversal, special files and the no-openat2 path."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom.api import insights as insights_api
from axiom.api.deps import resolve_in_project
from axiom.core import safe_open
from axiom.core.safe_open import ProjectDir, read_beneath
from axiom.services import ast_service, insights
from axiom.services.ast_service import MAX_FILE_BYTES, collect_source_files
from axiom.workers.analysis_worker import AnalysisWorker

pytestmark = pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")

SECRET = "def victim_secret_function():\n    return 'k3y'\n"


@pytest.fixture(params=["openat2", "fallback"])
def tree(request, tmp_path, monkeypatch):
    if request.param == "fallback":

        def unavailable(*_args):
            raise OSError(errno.ENOSYS, "no openat2")

        monkeypatch.setattr(safe_open, "_openat2", unavailable)
    root = tmp_path / "u1" / "proj"
    (root / "pkg").mkdir(parents=True)
    (root / "a.py").write_text("def mine():\n    return 1\n")
    (root / "pkg" / "b.py").write_text("def b():\n    return 2\n")
    victim = tmp_path / "u2" / "a.py"
    victim.parent.mkdir()
    victim.write_text(SECRET)
    return SimpleNamespace(root=root, victim=victim)


def _swap(path: Path, target: Path) -> None:
    path.unlink()
    path.symlink_to(target)


def test_file_swapped_for_a_symlink_after_the_check_is_not_parsed(tree):
    project = SimpleNamespace(root_path=str(tree.root))
    path = str(resolve_in_project(project, "a.py"))  # the request handler's check passes
    _swap(tree.root / "a.py", tree.victim)  # before the background job runs
    assert AnalysisWorker()._parse_one(path) is None
    assert AnalysisWorker()._parse_one(path, ProjectDir(tree.root)) is None


def test_directory_swapped_for_a_symlink_is_refused(tree):
    (tree.root / "pkg" / "b.py").unlink()
    (tree.root / "pkg").rmdir()
    (tree.root / "pkg").symlink_to(tree.victim.parent)
    with pytest.raises(PermissionError):
        read_beneath(tree.root, "pkg/a.py", 1000)


def test_root_swapped_for_a_symlink_is_refused(tree):
    tree.root.rename(tree.root.with_name("moved"))
    tree.root.symlink_to(tree.victim.parent)
    with pytest.raises(OSError):
        ProjectDir(tree.root)


def test_link_swapped_in_while_an_in_root_link_is_resolved_is_refused(tree, monkeypatch):
    (tree.root / "link.py").symlink_to(tree.root / "a.py")
    real = safe_open._relative_target

    def resolve_then_swap(root, rel):
        target = real(root, rel)
        _swap(tree.root / "a.py", tree.victim)
        return target

    monkeypatch.setattr(safe_open, "_relative_target", resolve_then_swap)
    with pytest.raises(OSError):
        read_beneath(tree.root, "link.py", 1000)


@pytest.mark.parametrize("absolute", [False, True])
def test_in_root_symlinks_are_followed(tree, absolute):
    (tree.root / "f.py").symlink_to(tree.root / "a.py" if absolute else "a.py")
    (tree.root / "d").symlink_to(tree.root / "pkg" if absolute else "pkg")
    assert read_beneath(tree.root, "f.py", 1000).startswith(b"def mine")
    assert read_beneath(tree.root, "d/b.py", 1000).startswith(b"def b")


@pytest.mark.parametrize("rel", ["../../u2/a.py", "pkg/../a.py", "/etc/hostname"])
def test_dotdot_and_absolute_paths_are_rejected(tree, rel):
    with pytest.raises(PermissionError):
        read_beneath(tree.root, rel, 1000)


def test_fifo_device_link_and_directory_are_rejected_without_blocking(tree):
    os.mkfifo(tree.root / "pipe.py")
    (tree.root / "null.py").symlink_to("/dev/null")
    for rel in ("pipe.py", "null.py", "pkg"):
        with pytest.raises(OSError):
            read_beneath(tree.root, rel, 1000)
    assert str(tree.root / "pipe.py") in collect_source_files(str(tree.root))  # did not hang


def test_size_cap(tree):
    (tree.root / "big.py").write_bytes(b"#" * (MAX_FILE_BYTES + 1))
    with pytest.raises(OSError) as err:
        read_beneath(tree.root, "big.py", MAX_FILE_BYTES)
    assert err.value.errno == errno.EFBIG
    result = AnalysisWorker()._parse_one(str(tree.root / "big.py"), ProjectDir(tree.root))
    assert result is not None and result[2] == []


def test_root_descriptor_is_closed(tree):
    with ProjectDir(tree.root) as project:
        fd = project._fd
    with pytest.raises(OSError):
        os.fstat(fd)


def test_workspace_scan_of_a_swapped_root_lists_nothing(tree):
    assert AnalysisWorker.collect_source_files(str(tree.root))
    tree.root.rename(tree.root.with_name("moved"))
    tree.root.symlink_to(tree.victim.parent)
    assert AnalysisWorker.collect_source_files(str(tree.root)) == []
    assert collect_source_files(str(tree.root))  # the CLI may be pointed at a linked checkout


async def test_root_swapped_mid_walk_brings_in_no_outside_names(tree, monkeypatch):
    other = tree.victim.parent  # same layout as the project, different names
    (other / "pkg").mkdir()
    (other / "pkg" / "victim_name.py").write_text(SECRET)
    (other / "pkg" / "victim_name.min.js").write_text("var k;\n")
    (tree.root / "pkg" / "mine.min.js").write_text("var m;\n")
    real = ast_service._read_head

    def swap_after_first_directory(*args):
        if not tree.root.is_symlink():
            tree.root.rename(tree.root.with_name("moved"))
            tree.root.symlink_to(other)
        return real(*args)

    monkeypatch.setattr(ast_service, "_read_head", swap_after_first_directory)
    skipped: list[str] = []
    files = collect_source_files(str(tree.root), skipped=skipped, canonical_root=True)
    assert files == [str(tree.root / "a.py"), str(tree.root / "pkg" / "b.py")]
    assert skipped == ["pkg/mine.min.js"]
    failed: list[str] = []
    await AnalysisWorker().analyze_paths(
        "swap-mid-walk", files, root=str(tree.root), full=True, failed=failed
    )
    assert failed and set(failed) <= {"a.py", "pkg/b.py"}  # refused, and only our own names


async def test_job_on_a_swapped_root_fails_every_file(tree):
    path = str(tree.root / "a.py")
    tree.root.rename(tree.root.with_name("moved"))
    tree.root.symlink_to(tree.victim.parent)
    failed: list[str] = []
    _, functions = await AnalysisWorker().analyze_paths(
        "swapped-root", [path], root=str(tree.root), full=True, failed=failed
    )
    assert failed == ["a.py"] and functions == []


@pytest.mark.parametrize("rooted", [True, False])
def test_insight_reader_refuses_a_swapped_file(tree, rooted):
    path = tree.root / "a.py"
    files = insights._Files(str(tree.root) if rooted else None)
    assert files.text(str(tree.root / "pkg" / "b.py")) is not None
    _swap(path, tree.victim)  # after the file was analysed
    assert files.text(str(path)) is None
    assert files.text(str(tree.victim)) is None or not rooted
    assert str(path) not in insights._Files(str(tree.root)).bare_sources(set())


def test_unused_imports_refuses_a_file_swapped_after_the_path_check(tree, monkeypatch):
    tree.victim.write_text("import other_tenant_secret_module\n")
    real = insights_api.resolve_in_project

    def check_then_swap(*args, **kwargs):
        path = real(*args, **kwargs)
        _swap(path, tree.victim)
        return path

    monkeypatch.setattr(insights_api, "resolve_in_project", check_then_swap)
    project = SimpleNamespace(root_path=str(tree.root))
    fn = SimpleNamespace(file_path=str(tree.root / "a.py"), language="python")
    assert insights_api._unused_imports(project, [fn]) == []  # type: ignore[arg-type,list-item]
