"""`axiom impact` with per-test coverage: union with the static graph, and when to refuse it."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from axiom import cli
from axiom.services import coverage_select as cov
from tests.coverage_repo import FILES, SOURCE, TESTS, make_repo, run_tests
from tests.unit.test_cli_insights import _git

DIRECT = "test_m.py::test_direct"
DISPATCH = "test_m.py::test_dispatch"
AGAIN = "test_m.py::TestStartup::test_again"


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = make_repo(tmp_path_factory.mktemp("cov"))
    cli.record_coverage(root, root / ".coverage")
    return root


@pytest.fixture
def repo(recorded: Path, tmp_path: Path) -> Path:
    root = tmp_path / "p"
    shutil.copytree(recorded, root)  # keeps mtimes; the sidecar names the old root
    return root


def impact(root: Path, capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, Any]:
    capsys.readouterr()
    assert cli.main(["impact", str(root), "--base", "HEAD", "--format", "json", *args]) == 0
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


def edit(root: Path, old: str, new: str, name: str = "m.py") -> None:
    """Change a committed file the way a developer would, so it counts as part of the change."""
    text = (root / name).read_text()
    assert old in text
    _git(root, "checkout", "-q", "-B", "feature")
    (root / name).write_text(text.replace(old, new))
    _git(root, "commit", "-qam", "edit")


def against_main(root: Path, capsys: pytest.CaptureFixture[str], *args: str) -> dict[str, Any]:
    capsys.readouterr()
    assert cli.main(["impact", str(root), "--base", "main", "--format", "json", *args]) == 0
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


def chosen(result: dict[str, Any]) -> dict[str, list[str]]:
    return {t["node_id"]: t["sources"] for t in result["tests"]}


def test_coverage_finds_what_the_call_graph_cannot(repo, capsys):
    edit(repo, "y = x * 2", "y = x * 3")
    res = against_main(repo, capsys)
    assert res["coverage"] == {"used": True, "reason": None}
    assert chosen(res) == {DISPATCH: ["coverage"]}
    assert res["run_all"] is False and res["unmapped"] == []


def test_union_keeps_static_tests_and_marks_both(repo, capsys):
    edit(repo, "return x + 1", "return x + 2")
    assert chosen(against_main(repo, capsys)) == {DIRECT: ["static", "coverage"]}


def test_deleted_line_selects_the_enclosing_functions_tests(repo, capsys):
    edit(repo, "    y = x * 2\n    return y\n", "    return x\n")
    assert DISPATCH in chosen(against_main(repo, capsys))


def test_removed_function_takes_every_test_that_ran_the_file_and_runs_all(repo, capsys):
    edit(repo, SOURCE[SOURCE.index("def _op_double") : SOURCE.index("def dispatch")], "")
    res = against_main(repo, capsys)
    assert set(chosen(res)) == {DIRECT, DISPATCH, AGAIN} and res["run_all"] is True


def test_import_time_code_still_runs_all(repo, capsys):
    """`_op_start` also runs at import: any test may depend on what it returns."""
    edit(repo, "return 1", "return 2")
    res = against_main(repo, capsys)
    assert AGAIN in chosen(res) and res["run_all"] is True


def test_fixture_only_execution_does_not_clear_run_all(tmp_path, capsys):
    """A module fixture runs in the first test's set-up only; the second depends on it too."""
    files = {
        "m.py": "def _build():\n    return 1\n\n\ndef make():\n    return globals()['_build']()\n",
        "test_m.py": "import pytest\n\nfrom m import make\n\n\n@pytest.fixture(scope='module')\n"
        "def made():\n    return make()\n\n\ndef test_a(made):\n    assert made\n\n\n"
        "def test_b(made):\n    assert made\n",
        ".gitignore": "__pycache__/\n",
    }
    root = make_repo(tmp_path, files)
    cli.record_coverage(root, root / ".coverage")
    edit(root, "return 1", "return 2")
    assert against_main(root, capsys)["run_all"] is True


def test_tests_the_recording_never_ran_are_selected(tmp_path, capsys):
    root = make_repo(tmp_path)
    run_tests(root, "-k", "test_direct")
    cli.record_coverage(root, root / ".coverage")
    edit(root, "return x + 1", "return x + 2")
    assert set(chosen(against_main(root, capsys))) == {DIRECT, DISPATCH, AGAIN}


def test_inherited_and_removed_tests(tmp_path, capsys):
    """An inherited test keeps the id pytest knows it by; a removed test is never named."""
    files = dict(FILES)
    files["base.py"] = "from m import dispatch\n\n\nclass Base:\n    def test_up(self):\n"
    files["base.py"] += '        assert dispatch("double", 1)\n'
    files["test_child.py"] = "from base import Base\n\n\nclass TestChild(Base):\n    pass\n"
    root = make_repo(tmp_path, files)
    cli.record_coverage(root, root / ".coverage")
    gone = TESTS[TESTS.index("@pytest.mark") : TESTS.index("class TestStartup")]
    edit(root, gone, "", "test_m.py")
    (root / "m.py").write_text(SOURCE.replace("y = x * 2", "y = x * 3"))
    _git(root, "commit", "-qam", "more")
    res = chosen(against_main(root, capsys))
    assert "test_child.py::TestChild::test_up" in res and DISPATCH not in res


def test_record_refuses_a_tree_the_tests_did_not_see(repo, capsys):
    data = repo / ".coverage"
    (repo / "m.py").write_text(SOURCE + "\n# dirty\n")
    with pytest.raises(RuntimeError, match="uncommitted"):
        cli.record_coverage(repo, data)
    _git(repo, "commit", "-qam", "after the run")
    with pytest.raises(RuntimeError, match="after the tests ran"):
        cli.record_coverage(repo, data)
    assert cli.main(["impact", str(repo), "--record-coverage"]) == 2
    run_tests(repo)
    assert cli.main(["impact", str(repo), "--record-coverage"]) == 0
    assert cli.main(["impact", str(repo)]) == 2  # --base is still needed to select


def test_record_refuses_a_checkout_that_only_deletes(repo):
    """Deleting a file leaves every remaining mtime older than the data; HEAD's log does not."""
    _git(repo, "checkout", "-q", "-b", "gone")
    _git(repo, "rm", "-q", ".gitignore")
    _git(repo, "commit", "-qm", "drop")
    reflog = repo / ".git" / "logs" / "HEAD"
    ran = (repo / ".coverage").stat().st_mtime_ns
    assert reflog.stat().st_mtime_ns > ran
    shutil.rmtree(repo / "__pycache__")
    with pytest.raises(RuntimeError, match="HEAD changed"):
        cli.record_coverage(repo, repo / ".coverage")


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        (lambda r: (r / ".coverage-axiom.json").unlink(), "not recorded"),
        (lambda r: (r / ".coverage-axiom.json").write_text("{}"), "sidecar is not valid"),
        (lambda r: (r / ".coverage").write_bytes(b"x"), "changed after"),
    ],
)
def test_stale_or_broken_data_falls_back_to_static(repo, capsys, spoil, why):
    edit(repo, "y = x * 2", "y = x * 3")
    spoil(repo)
    res = against_main(repo, capsys)
    assert why in res["coverage"]["reason"] and res["coverage"]["used"] is False
    assert res["tests"] == [] and res["run_all"] is True


def test_data_recorded_on_another_commit_is_not_used(repo, capsys):
    edit(repo, "y = x * 2", "y = x * 3")
    (repo / "m.py").write_text(SOURCE.replace("y = x * 2", "y = x * 4"))
    res = impact(repo, capsys)  # base is now the edit itself, not the recorded commit
    assert "not on the merge base" in res["coverage"]["reason"]


def test_missing_explicit_data_file_is_reported(repo, capsys):
    res = impact(repo, capsys, "--coverage", str(repo / "nope"))
    assert "cannot read" in res["coverage"]["reason"]


def _sidecar(data: bytes) -> bytes:
    return cov.sidecar_text("c" * 40, data, "/p").encode()


def test_load_refuses_a_database_that_is_not_coveragepys(recorded, tmp_path):
    """A view on a tenant's file could make coverage's own queries run for ever."""
    evil = tmp_path / "evil"
    shutil.copy(recorded / ".coverage", evil)
    with sqlite3.connect(evil) as db:
        db.execute("create view v as select 1")
    data = evil.read_bytes()
    with pytest.raises(cov.CoverageUnusable, match="schema"):
        cov.load(data, _sidecar(data))
    with pytest.raises(cov.CoverageUnusable, match="cannot be read"):
        cov.load(b"junk" * 100, _sidecar(b"junk" * 100))


@pytest.mark.parametrize(
    "poison",
    [
        "update context set context = x'00' where id = 1",
        "update file set path = x'00' where id = (select min(id) from file)",
        "update line_bits set numbits = 'text'",
    ],
)
def test_load_refuses_values_of_the_wrong_type(recorded, tmp_path, poison):
    """A tenant's file must end in a reason, never a traceback."""
    evil = tmp_path / "evil"
    shutil.copy(recorded / ".coverage", evil)
    with sqlite3.connect(evil) as db:
        db.execute(poison)
    data = evil.read_bytes()
    with pytest.raises(cov.CoverageUnusable):
        cov.load(data, _sidecar(data))


def test_deeply_nested_sidecar_is_refused():
    with pytest.raises(cov.CoverageUnusable, match="sidecar"):
        cov.load(b"", b"[" * 60_000)


@pytest.mark.parametrize("node", ["/etc/hostname::test_x", "../x.py::test_x"])
def test_recorded_ids_cannot_name_files_outside_the_project(recorded, node):
    result = {"tests": [], "unmapped": [], "run_all": False}
    data = cov.Recorded("c", {}, frozenset({node}))
    out = cov.apply(result, data, "c", [], set(), {}, root=str(recorded), is_test=lambda _: True)
    assert "project root" in out["coverage"]["reason"]


def test_load_bounds_memory_and_needs_test_contexts(recorded, tmp_path, monkeypatch):
    data = (recorded / ".coverage").read_bytes()
    monkeypatch.setattr(cov, "MAX_LINE_HITS", 3)
    with pytest.raises(cov.CoverageUnusable, match="too large"):
        cov.load(data, _sidecar(data))
    from coverage import CoverageData

    plain = CoverageData(basename=str(tmp_path / "plain"))
    plain.add_lines({"/p/m.py": [1]})
    data = (tmp_path / "plain").read_bytes()
    monkeypatch.undo()
    with pytest.raises(cov.CoverageUnusable, match="per-test"):
        cov.load(data, _sidecar(data))


def test_ids_from_another_rootdir_are_refused(recorded):
    result = {"tests": [], "unmapped": [], "run_all": False}
    other = cov.Recorded("c", {}, frozenset({"elsewhere/test_x.py::test_x"}))
    out = cov.apply(result, other, "c", [], set(), {}, root=str(recorded), is_test=lambda _: True)
    assert "project root" in out["coverage"]["reason"]
    assert os.path.isfile(recorded / "test_m.py")


def test_ids_that_are_not_plain_functions_are_still_selected(tmp_path, capsys):
    """Doctests and factory-made tests have no `def` of their own name."""
    files = dict(FILES)
    files["d.py"] = 'def _op_twice(x):\n    return x * 2\n\n\ndef show():\n    """\n'
    files[
        "d.py"
    ] += '    >>> from m import dispatch\n    >>> dispatch("double", 2)\n    4\n    """\n'
    files["test_made.py"] = "from m import dispatch\n\n\ndef _make():\n    def check():\n"
    files["test_made.py"] += '        assert dispatch("double", 1)\n\n    return check\n\n\n'
    files["test_made.py"] += "test_made = _make()\n"
    root = make_repo(tmp_path, files)
    run_tests(root, "--doctest-modules")
    cli.record_coverage(root, root / ".coverage")
    edit(root, "y = x * 2", "y = x * 3")
    res = chosen(against_main(root, capsys))
    assert {"d.py::d.show", "test_made.py::test_made"} <= set(res)
