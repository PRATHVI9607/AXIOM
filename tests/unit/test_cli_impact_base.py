"""`axiom impact` against the base revision: changes no current function accounts for."""

from __future__ import annotations

import pytest

from axiom import cli
from tests.conftest import write_files
from tests.unit.test_cli_insights import _git

PY_TEST = "from m import a\n\n\ndef test_a():\n    assert a()\n"


def _commit_base(repo) -> None:
    """Commit everything on `main` and switch to a `feature` branch."""
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "checkout", "-q", "-b", "feature")


def _impact(tmp_path, capsys, files: dict[str, str], edits: dict[str, str]) -> str:
    """Output of `axiom impact --fail-safe` for a branch that applies `edits` to `files`."""
    write_files(tmp_path, files)
    _commit_base(tmp_path)
    write_files(tmp_path, edits)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "edit")
    args = ["impact", str(tmp_path), "--base", "main", "--format", "pytest", "--fail-safe"]
    assert cli.main(args) == 0
    return capsys.readouterr().out.strip()


# name: (files, edited file, old text, new text) -- every function in them is reached by a test
MODULE_LEVEL = {
    "c_define": (
        {
            "lib.c": "#define MAX 10\n\nint cap(int x) {\n    return x > MAX ? MAX : x;\n}\n",
            "tests/test_lib.c": "int test_cap(void) {\n    return cap(20) == 10;\n}\n",
        },
        "lib.c",
        "MAX 10",
        "MAX 11",
    ),
    "rust_attribute": (
        {
            "src/lib.rs": "#[derive(Debug, PartialEq)]\npub struct P { x: i32 }\n\n"
            "pub fn mk() -> P {\n    P { x: 1 }\n}\n",
            "tests/test_lib.rs": "fn test_mk() {\n    let p = mk();\n}\n",
        },
        "src/lib.rs",
        "Debug, PartialEq",
        "Debug",
    ),
    "go_build_tag": (
        {
            "lib.go": "//go:build linux\n\npackage lib\n\nfunc Mk() int {\n\treturn 1\n}\n",
            "lib_test.go": "package lib\n\nfunc TestMk() {\n\tMk()\n}\n",
        },
        "lib.go",
        "linux",
        "darwin",
    ),
    "js_private_field": (
        {
            "src/c.js": "export class C {\n  #n = 1;\n  get() {\n    return this.#n;\n  }\n}\n",
            "src/c.test.js": "import { C } from './c';\nfunction testGet() {\n"
            "  const c = new C();\n  return c.get();\n}\n",
        },
        "src/c.js",
        "#n = 1",
        "#n = 2",
    ),
    "py_continuation_line": (
        {
            "m.py": "TOTAL = (2\n    * 3)\n\n\ndef a():\n    return TOTAL\n",
            "tests/test_m.py": PY_TEST,
        },
        "m.py",
        "* 3",
        "* 4",
    ),
    "test_helper_constant": (
        {
            "tests/helpers.py": "USER = 'alice'\n\n\ndef mk():\n    return 1\n",
            "tests/test_h.py": "from tests.helpers import mk\n\n\ndef test_mk():\n    assert mk()\n",
        },
        "tests/helpers.py",
        "alice",
        "bob",
    ),
}


@pytest.mark.parametrize("case", MODULE_LEVEL)
def test_module_level_change_runs_all(tmp_path, capsys, case):
    files, name, old, new = MODULE_LEVEL[case]
    assert _impact(tmp_path, capsys, files, {name: files[name].replace(old, new)}) == "ALL"


@pytest.mark.parametrize("case", MODULE_LEVEL)
def test_comment_only_change_is_not_run_all(tmp_path, capsys, case):
    """Control for the cases above: their functions are all reached, so only the edit decides."""
    files, name, _, _ = MODULE_LEVEL[case]
    comment = "# note\n" if name.endswith(".py") else "// note\n"
    assert _impact(tmp_path, capsys, files, {name: files[name] + comment}) != "ALL"


@pytest.mark.parametrize(
    "after",
    ["def a():\n    return 1\n", "def a():\n    return 1\n\n\ndef renamed():\n    return 2\n"],
    ids=["deleted", "renamed"],
)
def test_vanished_function_runs_all(tmp_path, capsys, after):
    files = {
        "m.py": "def a():\n    return 1\n\n\ndef b():\n    return 2\n",
        "tests/test_m.py": PY_TEST,
    }
    assert _impact(tmp_path, capsys, files, {"m.py": after}) == "ALL"


@pytest.mark.parametrize(
    "decorator, runs_all",
    [("property", False), ("functools.cached_property", False), ("registry.add", True)],
)
def test_new_decorated_method(tmp_path, capsys, decorator, runs_all):
    files = {
        "registry.py": "def add(f):\n    return f\n",
        "m.py": "import functools\n\nimport registry\n\n\nclass C:\n    def a(self):\n"
        "        return 1\n",
        "tests/test_m.py": "from m import C\n\n\ndef test_a():\n    assert C().a()\n",
    }
    new = f"\n    @{decorator}\n    def b(self):\n        return 1\n"
    after = files["m.py"].replace("return 1", "return self.b") + new
    out = _impact(tmp_path, capsys, files, {"m.py": after})
    assert (out == "ALL") is runs_all


def test_comment_and_body_changes_stay_selective(tmp_path, capsys):
    files = {"m.py": "# old note\nLIMIT = 1\n\n\ndef a():\n    return LIMIT\n"}
    files["tests/test_m.py"] = PY_TEST
    after = "# new note\nLIMIT = 1  # why\n\n\ndef a():\n    return LIMIT + 0\n"
    assert _impact(tmp_path, capsys, files, {"m.py": after}) == "tests/test_m.py::test_a"


TEST_FILE = "from m import a\n\nEXPECTED = 1\n\n\ndef test_a():\n    assert a() == EXPECTED\n"


@pytest.mark.parametrize(
    "other, expected",
    [
        ("from tests.test_m import EXPECTED\n\n\ndef test_o():\n    assert EXPECTED\n", "ALL"),
        ("from tests import test_m\n\nSAME = test_m.EXPECTED\n", "ALL"),  # no functions
        ("def test_o():\n    pass\n", "tests/test_m.py::test_a"),
    ],
    ids=["imported", "imported-by-module-code", "not-imported"],
)
def test_module_change_in_a_test_file(tmp_path, capsys, other, expected):
    files = {
        "m.py": "def a():\n    return 1\n",
        "tests/test_m.py": TEST_FILE,
        "tests/test_other.py": other,
    }
    edit = {"tests/test_m.py": TEST_FILE.replace("= 1", "= 2")}
    assert _impact(tmp_path, capsys, files, edit) == expected


TWO = "def a():\n    return 1\n\n\ndef b():\n    return 2\n"
TWO_TESTS = (
    "from m import a, b\n\n\ndef test_a():\n    assert a()\n\n\ndef test_b():\n    assert b()\n"
)


def test_one_function_edit_selects_only_its_tests(tmp_path, capsys):
    files = {"m.py": TWO, "tests/test_m.py": TWO_TESTS}
    out = _impact(tmp_path, capsys, files, {"m.py": TWO.replace("return 2", "return 3")})
    assert out == "tests/test_m.py::test_b"


def test_pure_rename_runs_all_and_is_never_an_empty_selection(tmp_path, capsys):
    """`changed_hunks` reports [] for a rename without edits; importers of the old name break."""
    write_files(tmp_path, {"m.py": TWO, "tests/test_m.py": TWO_TESTS})
    _commit_base(tmp_path)
    _git(tmp_path, "mv", "m.py", "moved.py")
    _git(tmp_path, "commit", "-qm", "rename")
    files, _ = cli.impact_inputs(tmp_path, "main")
    assert files == {"moved.py": None, "m.py": None}
    args = ["impact", str(tmp_path), "--base", "main", "--format", "pytest", "--fail-safe"]
    assert cli.main(args) == 0 and capsys.readouterr().out.strip() == "ALL"


def test_retargeted_symlink_runs_all(tmp_path, capsys):
    write_files(tmp_path, {"a.json": "1\n", "b.json": "2\n", "tests/test_m.py": "x = 1\n"})
    (tmp_path / "config.json").symlink_to("a.json")
    _commit_base(tmp_path)
    (tmp_path / "config.json").unlink()
    (tmp_path / "config.json").symlink_to("b.json")
    _git(tmp_path, "commit", "-qam", "retarget")
    args = ["impact", str(tmp_path), "--base", "main", "--format", "pytest", "--fail-safe"]
    assert cli.main(args) == 0 and capsys.readouterr().out.strip() == "ALL"


@pytest.mark.parametrize(
    "config, path, runs_all",
    [
        ('[tool.pytest.ini_options]\naddopts = "--doctest-glob=*.rst"\n', "docs/use.rst", True),
        ('[tool.pytest.ini_options]\naddopts = ["--doctest-glob", "README*"]\n', "README.md", True),
        ("", "docs/test_use.txt", True),  # pytest runs test*.txt without being asked
        ('[tool.pytest.ini_options]\naddopts = "--doctest-glob=*.rst"\n', "README.md", False),
        ("", "docs/use.rst", False),
        # a pattern with a directory: pytest matches it against the end of the absolute path
        ("[pytest]\naddopts = --doctest-glob=docs/*.rst\n", "docs/api.rst", True),
    ],
)
def test_documentation_pytest_runs_is_not_documentation(tmp_path, capsys, config, path, runs_all):
    files = {"m.py": "def a():\n    return 1\n", "tests/test_m.py": PY_TEST, path: ">>> 1\n1\n"}
    files["pyproject.toml"] = config
    out = _impact(tmp_path, capsys, files, {path: ">>> 1\n2\n"})
    assert (out == "ALL") is runs_all


def test_uncommitted_edit_is_part_of_the_change(tmp_path, capsys):
    """A local edit not yet committed must select its tests, never report an empty change."""
    write_files(tmp_path, {"m.py": TWO, "tests/test_m.py": TWO_TESTS})
    _commit_base(tmp_path)
    write_files(tmp_path, {"m.py": TWO.replace("return 2", "return 3")})  # not committed
    args = ["impact", str(tmp_path), "--base", "main", "--format", "pytest", "--fail-safe"]
    assert cli.main(args) == 0
    assert capsys.readouterr().out.strip() == "tests/test_m.py::test_b"


def test_uncommitted_deletion_runs_all(tmp_path, capsys):
    """A source file deleted locally removes functions tests may need: run everything."""
    write_files(
        tmp_path, {"m.py": TWO, "n.py": "def c():\n    return 3\n", "tests/test_m.py": TWO_TESTS}
    )
    _commit_base(tmp_path)
    (tmp_path / "n.py").unlink()  # not committed
    args = ["impact", str(tmp_path), "--base", "main", "--format", "pytest", "--fail-safe"]
    assert cli.main(args) == 0
    assert capsys.readouterr().out.strip() == "ALL"
