"""`axiom impact` with per-test coverage: union with the static graph, and when to refuse it."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from axiom import cli
from axiom.services import coverage_select as cov
from tests.coverage_repo import FILES, SOURCE, TESTS, make_repo, record, recording_command
from tests.unit.test_cli_insights import _git

DIRECT = "test_m.py::test_direct"
DISPATCH = "test_m.py::test_dispatch"
AGAIN = "test_m.py::TestStartup::test_again"


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_repo(tmp_path_factory.mktemp("cov"))


@pytest.fixture
def repo(recorded: Path, tmp_path: Path) -> Path:
    root = tmp_path / "p"
    shutil.copytree(recorded, root)  # the sidecar names the old root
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
    assert res["run_all"] is True and res["unmapped"]  # coverage only adds tests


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
    assert set(chosen(res)) == {DIRECT, DISPATCH, AGAIN}
    assert res["run_all"] is True and "import/collection" in res["reason"]


def test_a_value_cached_by_an_earlier_test_still_runs_all(tmp_path, capsys):
    """Only test_a executes `load`, yet test_b fails too: coverage may never lift `run_all`."""
    files = {
        "loader.txt": "load",
        "m.py": "import sys\nfrom pathlib import Path\n\n_cache = {}\n"
        "NAME = (Path(__file__).parent / 'loader.txt').read_text()\n\n\ndef load():\n    value = 1\n    return value\n\n\n"
        'def get():\n    if "v" not in _cache:\n        _cache["v"] = getattr(sys.modules[__name__], NAME)()\n'
        '    return _cache["v"]\n',
        "test_m.py": "from m import get\n\n\ndef test_a():\n    assert get() == 1\n\n\n"
        "def test_b():\n    assert get() == 1\n",
        ".gitignore": "__pycache__/\n",
    }
    root = make_repo(tmp_path, files)
    edit(root, "value = 1", "value = 2")
    res = against_main(root, capsys)
    assert res["run_all"] is True and res["unmapped"]


def test_tests_the_recording_never_ran_are_selected(tmp_path, capsys):
    root = make_repo(tmp_path)
    record(root, "-k", "test_direct")
    edit(root, "return x + 1", "return x + 2")
    assert set(chosen(against_main(root, capsys))) == {DIRECT, DISPATCH, AGAIN}


def test_inherited_and_removed_tests(tmp_path, capsys):
    """An inherited test keeps the id pytest knows it by; a removed test is never named."""
    files = dict(FILES)
    files["base.py"] = "from m import dispatch\n\n\nclass Base:\n    def test_up(self):\n"
    files["base.py"] += '        assert dispatch("double", 1)\n'
    files["test_child.py"] = "from base import Base\n\n\nclass TestChild(Base):\n    pass\n"
    root = make_repo(tmp_path, files)
    gone = TESTS[TESTS.index("@pytest.mark") : TESTS.index("class TestStartup")]
    edit(root, gone, "", "test_m.py")
    (root / "m.py").write_text(SOURCE.replace("y = x * 2", "y = x * 3"))
    _git(root, "commit", "-qam", "more")
    res = chosen(against_main(root, capsys))
    assert "test_child.py::TestChild::test_up" in res and DISPATCH not in res


def _then(*git: str) -> list[str]:
    """A test command after which someone runs git in the work tree, before it returns."""
    script = "import subprocess, sys\nsubprocess.run(sys.argv[1:], check=True)\n"
    script += "".join(f"subprocess.run(['git', *{g.split()!r}], check=True)\n" for g in git)
    return [sys.executable, "-c", script, *recording_command()]


@pytest.mark.parametrize(
    "during",
    [("checkout -q other",), ("checkout -q other", "checkout -q main")],
    ids=["checkout", "there-and-back"],
)
def test_record_refuses_a_checkout_during_the_run(repo, during):
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "m.py").write_text(SOURCE.replace("x * 2", "x * 3"))
    _git(repo, "commit", "-qam", "other")
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(RuntimeError, match="changed while the tests ran"):
        cli.record_coverage(repo, repo / ".coverage", _then(*during))
    assert not (repo / ".coverage-axiom.json").exists()


def test_record_refuses_what_it_cannot_vouch_for(repo):
    data = repo / ".coverage"
    (repo / "m.py").write_text(SOURCE + "\n# dirty\n")
    with pytest.raises(RuntimeError, match="uncommitted"):
        cli.record_coverage(repo, data, recording_command())
    _git(repo, "checkout", "-q", "m.py")
    with pytest.raises(RuntimeError, match="wrote no coverage data"):  # old data is not reused
        cli.record_coverage(repo, data, [sys.executable, "-c", ""])
    with pytest.raises(RuntimeError, match="exited with 3"):
        cli.record_coverage(repo, data, [sys.executable, "-c", "raise SystemExit(3)"])
    with pytest.raises(RuntimeError, match="cannot run"):
        cli.record_coverage(repo, data, [str(repo / "nothing")])
    with pytest.raises(RuntimeError, match="not overwriting"):
        cli.record_coverage(repo, repo / "m.py", recording_command())
    assert (repo / "m.py").read_text() == SOURCE


def test_record_from_the_command_line(repo):
    assert cli.main(["impact", str(repo), "--record-coverage"]) == 2
    assert cli.main(["impact", str(repo), "--record-coverage", "--", *recording_command()]) == 0
    assert cli.main(["impact", str(repo)]) == 2  # --base is still needed to select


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
    with closing(sqlite3.connect(evil)) as db, db:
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
    with closing(sqlite3.connect(evil)) as db, db:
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
    record(root, "--doctest-modules")
    edit(root, "y = x * 2", "y = x * 3")
    res = chosen(against_main(root, capsys))
    assert {"d.py::d.show", "test_made.py::test_made"} <= set(res)


def test_branch_data_is_read_too(tmp_path, capsys):
    root = make_repo(tmp_path)
    record(root, "--cov-branch")
    edit(root, "y = x * 2", "y = x * 3")
    assert chosen(against_main(root, capsys)) == {DISPATCH: ["coverage"]}


def test_without_the_extra_the_reason_names_it(recorded, monkeypatch):
    monkeypatch.setattr(cov, "SCHEMA", "")
    with pytest.raises(cov.CoverageUnusable, match=r"loki-axiom\[coverage\]"):
        cov.load(b"", b"")


def _poisoned(recorded: Path, tmp_path: Path, sql: str, *values: object) -> bytes:
    evil = tmp_path / "evil"
    shutil.copy(recorded / ".coverage", evil)
    with closing(sqlite3.connect(evil)) as db, db:
        db.execute(sql, values)
    return evil.read_bytes()


@pytest.mark.parametrize("fill", [b"\xff", b"\x00"], ids=["every-line", "all-zero"])
@pytest.mark.timed
def test_a_huge_blob_costs_neither_memory_nor_time(recorded, tmp_path, monkeypatch, fill):
    """512 KiB of set bits is 4 million lines: it must be refused before being expanded."""
    monkeypatch.setattr(cov, "MAX_LINE_HITS", 100_000)
    data = _poisoned(recorded, tmp_path, "update line_bits set numbits = ?", fill * 512 * 1024)
    tracemalloc.start()
    started = time.perf_counter()
    try:
        cov.load(data, _sidecar(data))
    except cov.CoverageUnusable as exc:
        assert fill == b"\xff" and str(exc) == cov.TOO_LARGE
    else:
        assert fill == b"\x00"  # no lines at all: harmless once skipping it is cheap
    finally:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    assert peak < 40 * 1024 * 1024 and time.perf_counter() - started < 20


@pytest.mark.parametrize("limit", ["MAX_LINES", "MAX_NAMES"])
def test_distinct_lines_and_names_are_capped(recorded, monkeypatch, limit):
    monkeypatch.setattr(cov, limit, 2)
    data = (recorded / ".coverage").read_bytes()
    with pytest.raises(cov.CoverageUnusable, match="too large"):
        cov.load(data, _sidecar(data))


@pytest.mark.parametrize("damage", ["header", "page"])
def test_a_damaged_database_is_refused(recorded, damage):
    data = bytearray((recorded / ".coverage").read_bytes())
    if damage == "header":  # claims free pages it lacks: every query would still succeed
        data[36:40] = (5).to_bytes(4, "big")
    else:
        with closing(sqlite3.connect(recorded / ".coverage")) as db:
            size = db.execute("PRAGMA page_size").fetchone()[0]
            query = "select rootpage from sqlite_master where name = 'line_bits'"
            root = db.execute(query).fetchone()[0]
        data[(root - 1) * size : root * size] = b"\xa5" * size
    with pytest.raises(cov.CoverageUnusable, match="damaged|cannot be read"):
        cov.load(bytes(data), _sidecar(bytes(data)))


_COMPACT_PROBE = """
import sqlite3, tracemalloc
from contextlib import closing
from coverage.sqldata import SCHEMA
from axiom.services import coverage_select as cov
with closing(sqlite3.connect(":memory:")) as db:
    db.executescript(SCHEMA)
    db.execute("insert into file values (1, 'm.py')")
    for c in range(1, 5):
        db.execute("insert into context values (?, ?)", (c, f"t.py::test_{c}|run"))
        db.execute("insert into line_bits values (1, ?, ?)", (c, b"\\xff" * 125_000))
    db.commit()
    data = db.serialize()
tracemalloc.start()
loaded = cov.load(data, cov.sidecar_text("c" * 40, data, "/p").encode())
print(len(loaded.lines["m.py"]), tracemalloc.get_traced_memory()[1])
"""


def test_many_lines_and_contexts_stay_compact():
    """1M lines run by 4 tests each, under every cap, once took half a GiB per request.

    Measured in a fresh interpreter: tracemalloc is process-wide, so threads left by
    earlier tests would otherwise count towards the peak.
    """
    out = subprocess.run(
        [sys.executable, "-c", _COMPACT_PROBE],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parents[2],
    ).stdout.split()
    assert int(out[0]) == 999_999  # line 0 does not exist
    assert int(out[1]) < 220 * 1024 * 1024


def test_only_two_loads_hold_data_at_once(monkeypatch):
    monkeypatch.setattr(cov, "LOAD_WAIT_SECONDS", 30.0)
    lock, running, most = threading.Lock(), [0], [0]

    def use() -> None:
        with cov.slot() as free:
            assert free
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: use(), range(8)))
    assert most[0] == 2


def test_fast_mode_needs_a_recording(repo, capsys):
    edit(repo, "return x + 1", "return x + 2")
    (repo / ".coverage").unlink()
    res = against_main(repo, capsys, "--mode", "fast")
    assert res["mode"] == "safe" and cov.FAST_NEEDS_RECORDING in res["mode_note"]


def test_fast_mode_narrows_and_lifts_run_all(repo, capsys):
    edit(repo, "y = x * 2", "y = x * 3")
    res = against_main(repo, capsys, "--mode", "fast")
    assert res["mode"] == "fast" and res["mode_note"] == cov.FAST_NOTE
    assert set(chosen(res)) == {DISPATCH} and res["run_all"] is False


def test_fast_mode_misses_a_cached_value_and_safe_mode_does_not(tmp_path, capsys):
    """The known blind spot: only test_a executes `load`, yet test_b fails too."""
    files = {
        "m.py": "_cache = {}\n\n\ndef load():\n    value = 1\n    return value\n\n\n"
        'def get():\n    if "v" not in _cache:\n        _cache["v"] = globals()["load"]()\n'
        '    return _cache["v"]\n',
        "test_m.py": "from m import get\n\n\ndef test_a():\n    assert get() == 1\n\n\n"
        "def test_b():\n    assert get() == 1\n",
        ".gitignore": "__pycache__/\n",
    }
    root = make_repo(tmp_path, files)
    edit(root, "value = 1", "value = 2")
    assert set(chosen(against_main(root, capsys, "--mode", "fast"))) == {"test_m.py::test_a"}
    assert set(chosen(against_main(root, capsys))) == {"test_m.py::test_a", "test_m.py::test_b"}


def test_fast_mode_runs_all_for_a_collection_hook(tmp_path, capsys):
    """The hook runs outside every test context: no list of tests covers it."""
    files = {
        "conftest.py": "def pytest_collection_modifyitems(items):\n    for item in items:\n"
        "        item.name\n",
        "m.py": "def helper(x):\n    return x + 1\n",
        "test_m.py": "from m import helper\n\n\ndef test_a():\n    assert helper(1)\n",
        ".gitignore": "__pycache__/\n",
    }
    root = make_repo(tmp_path, files)
    edit(root, "item.name", "raise RuntimeError", "conftest.py")
    res = against_main(root, capsys, "--mode", "fast")
    assert res["mode"] == "fast" and res["run_all"] is True
    assert "import/collection" in res["reason"]


def test_fast_mode_selects_test_files_that_no_longer_collect(tmp_path, capsys):
    files = {
        "m.py": "def helper(x):\n    return x + 1\n\n\ndef other():\n    return 1\n",
        "test_m.py": "from m import helper, other\n\n\ndef test_a():\n    assert helper(1)\n\n\n"
        "def test_b():\n    assert True\n",
        ".gitignore": "__pycache__/\n",
    }
    root = make_repo(tmp_path, files)
    edit(root, "\n\ndef other():\n    return 1\n", "")
    assert set(chosen(against_main(root, capsys, "--mode", "fast"))) >= {
        "test_m.py::test_a",
        "test_m.py::test_b",
    }


def test_fast_mode_does_not_run_all_for_a_new_function(repo, capsys):
    edit(repo, "def dispatch", "def fresh():\n    return 3\n\n\ndef dispatch")
    res = against_main(repo, capsys, "--mode", "fast")
    assert res["mode"] == "fast" and res["run_all"] is False
