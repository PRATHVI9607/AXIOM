"""Which function ids count as changed for test impact (line ranges, module-level, test files)."""

from __future__ import annotations

import pytest

from axiom.cli import is_test_path, load_project
from axiom.services import insights as ins
from axiom.services.insights_view import changed_ids, stripper
from tests.conftest import write_files

SRC = """import os

LIMIT = 3


def compute():
    return LIMIT


def orphan():
    return 2
"""


def _project(tmp_path):
    write_files(
        tmp_path,
        {
            "app.py": SRC,
            "consts.py": "TIMEOUT = 5\n",
            "README.md": "docs\n",
            "tests/conftest.py": "def tree():\n    return 1\n",
            "tests/test_mod.py": (
                "from app import compute\n\n\ndef fixture_like():\n    return 1\n\n\n"
                "def test_tested(tree):\n    assert compute()\n\n\ndef test_two():\n    pass\n"
            ),
        },
    )
    fns, graph = load_project(tmp_path)
    return fns, graph, str(tmp_path)


def _impact(tmp_path, changes, base=None):
    fns, graph, root = _project(tmp_path)
    if base is None:  # every existing file as it is now: nothing vanished or moved at module level
        base = {n: (tmp_path / n).read_text() for n in changes if (tmp_path / n).is_file()}
    rel = stripper(root)

    def is_test(path: str) -> bool:
        return is_test_path(rel(path))

    changed = changed_ids(fns, changes, set(), root, is_test=is_test, base=base)
    res = ins.test_impact(graph, fns, changed, is_test=is_test)
    by_id = {f.id: f.function_name for f in fns}
    return (
        sorted(t["name"] for t in res["tests"]),
        sorted(by_id.get(u, u) for u in res["unmapped"]),
        res["run_all"],
    )


def test_only_overlapping_functions_are_changed(tmp_path):
    assert _impact(tmp_path, {"app.py": [(7, 7)]}) == (["test_tested"], [], False)
    assert _impact(tmp_path, {"app.py": [(11, 11)]}) == ([], ["orphan"], True)
    # blank and comment lines outside functions change nothing
    assert _impact(tmp_path, {"app.py": [(4, 5)]}) == ([], [], False)


def test_new_file_marks_everything(tmp_path):
    assert _impact(tmp_path, {"app.py": None}) == (["test_tested"], ["orphan"], True)


def test_module_level_change_runs_all(tmp_path):
    old = {"app.py": SRC.replace("LIMIT = 3", "LIMIT = 4")}
    assert _impact(tmp_path, {"app.py": [(3, 3)]}, old) == ([], ["app.py"], True)
    assert _impact(tmp_path, {"consts.py": [(1, 1)]}) == ([], ["consts.py"], True)
    assert _impact(tmp_path, {"consts.py": None}) == ([], ["consts.py"], True)


def test_changed_test_file_selects_its_tests_only(tmp_path):
    expected = (["test_tested", "test_two"], [], False)
    assert _impact(tmp_path, {"tests/test_mod.py": [(5, 5)]}) == expected
    assert _impact(tmp_path, {"tests/test_mod.py": None}) == expected


def test_shared_test_support_runs_all(tmp_path):
    # pytest injects conftest fixtures: no call edge says which tests use them
    assert _impact(tmp_path, {"tests/conftest.py": [(2, 2)]}) == (
        [],
        ["tests/conftest.py"],
        True,
    )


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "CHANGELOG.rst",
        "CONTRIBUTING.md",
        "docs/guide/setup.md",
        "LICENSE",
        "vendor/LICENSE.txt",
        "../README.md",
    ],
)
def test_documentation_selects_nothing(tmp_path, path):
    assert _impact(tmp_path, {path: None}) == ([], [], False)


@pytest.mark.parametrize(
    "path",
    [
        "package.json",
        "config/app.yaml",
        "pyproject.toml",
        "setup.cfg",
        "tox.ini",
        "poetry.lock",
        "requirements.txt",
        "requirements-dev.txt",
        "docs/requirements.txt",
        "VERSION.txt",
        "allowlist.txt",
        "notes.md",
        "src/docs/prompt.txt",
        "constraints.txt",
        "tests/data/input.txt",
        "src/prompt.md",
        "Dockerfile",
        ".env",
        "../poetry.lock",
        "gone.py",  # deleted source file
        "tests/test_gone.py",
        "other/conftest.py",
    ],
)
def test_unmappable_changes_run_all(tmp_path, path):
    for ranges in (None, []):
        assert _impact(tmp_path, {path: ranges}) == ([], [path], True)


def test_conftest_runs_all_even_when_a_test_reaches_it(tmp_path):
    write_files(tmp_path, {"sub/conftest.py": "def helper():\n    return 1\n"})
    write_files(
        tmp_path,
        {"sub/test_x.py": "from conftest import helper\n\n\ndef test_x():\n    helper()\n"},
    )
    assert _impact(tmp_path, {"sub/conftest.py": [(2, 2)]})[2] is True


def test_line_ranges_without_the_old_file_run_all(tmp_path):
    assert _impact(tmp_path, {"app.py": [(7, 7)]}, base={}) == (["test_tested"], ["app.py"], True)


def test_helper_id_in_a_test_file_selects_that_files_tests(tmp_path):
    fns, graph, root = _project(tmp_path)
    helper = next(f.id for f in fns if f.function_name == "fixture_like")
    res = ins.test_impact(graph, fns, {helper}, is_test=lambda p: is_test_path(stripper(root)(p)))
    assert sorted(t["name"] for t in res["tests"]) == ["test_tested", "test_two"]
    assert res["run_all"] is False
