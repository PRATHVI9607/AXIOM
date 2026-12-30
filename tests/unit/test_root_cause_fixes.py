# Regression tests: clone buckets, FAS minimality, `.get` trigger and `check --base` hunk gating.
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from axiom import cli
from axiom.services import insights as ins
from axiom.services.ast_service import ParsedFunction
from axiom.services.patch_service import PatchGenerator
from tests.conftest import write_files


def test_large_families_of_near_clones_stay_in_one_group() -> None:
    body = "".join(f"    v{i} = a.f{i}(b, {i}) + c[{i}]\n" for i in range(20))
    fns = []
    for k in range(60):  # distinct token streams (k + 2 repeats) with one shared shingle set
        src = f"def f{k}(a, b, c):\n{body}" + "    a = a + a\n" * (k + 2)
        fns.append(ParsedFunction(str(k), f"m{k}.py", "python", f"f{k}", 1, k + 23, src))
    (group,) = ins.clones(fns)
    assert len(group["members"]) == 60


def test_minimality_pass_is_not_skipped_on_huge_components() -> None:
    n = 2002
    edges = [(i, i + 1, 1.0) for i in range(n - 1)] + [(i, i + 2, 1.0) for i in range(n - 2)]
    back = (n - 1, 0, 0.5)
    redundant = edges[n - 1 :]  # forward edges wrongly reported as feedback edges
    assert ins._prune_fas(n, [*edges, back], [*redundant, back]) == [back]


def test_null_check_sees_get_split_from_its_dot() -> None:
    code = "def f(d):\n    return d. get('a').strip()\n"
    found = PatchGenerator().generate(code, file_path="a.py", language="python")
    assert "unchecked_null" in {c.pattern for c in found}


# ── check --base gates changed lines only ─────────────────────────────────
def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


SHELL = "def run(request):\n    os.system(request.args['c'])\n"
LEGACY = (
    "import os\nimport hashlib\n\nOLD = hashlib.md5(b'x')\n\n\n"
    + SHELL
    + "\n\ndef ok():\n    return 1\n"
)


def _repo(root: Path, files: dict[str, str]) -> None:
    _git(root, "init", "-q", "-b", "main")
    write_files(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")


def _gated(root: Path, capsys: pytest.CaptureFixture[str]) -> set[tuple[str, str]]:
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    cli.main(
        ["check", str(root), "--base", "HEAD~1", "--format", "json", "--no-cache", "--threshold=0"]
    )
    return {(f["file"], f["function"]) for f in json.loads(capsys.readouterr().out)["findings"]}


def test_base_ignores_untouched_findings_of_a_changed_file(tmp_path, capsys) -> None:
    _repo(tmp_path, {"a.py": LEGACY})
    write_files(tmp_path, {"a.py": LEGACY.replace("return 1", "return 2")})
    assert _gated(tmp_path, capsys) == {("a.py", "ok")}


def test_base_gates_a_changed_line_of_a_module_statement(tmp_path, capsys) -> None:
    code = "API_KEY = (\n    'sk-live-9f8a7b6c5d4e3f2a1b0c'\n)\n"
    _repo(tmp_path, {"a.py": code})
    write_files(tmp_path, {"a.py": code.replace("9f8a", "1111")})
    assert ("a.py", "<module>") in _gated(tmp_path, capsys)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("def f(x):\n    x = clean(x)\n    return x\n", "def f(x):\n    return x\n"),
        ("@auth\ndef f(x):\n    return x\n", "def f(x):\n    return x\n"),
        ("Q = '''SELECT a\nFROM t\nWHERE 1'''\ndef f(c):\n    c.execute(Q)\n",
         "Q = '''SELECT a\nFROM t\nWHERE 2'''\ndef f(c):\n    c.execute(Q)\n"),
    ],
    ids=["deleted-line", "removed-decorator", "sql-constant"],
)  # fmt: skip
def test_base_gates_function_affected_by_the_change(tmp_path, capsys, old, new) -> None:
    _repo(tmp_path, {"a.py": old + "\n\ndef other():\n    return 1\n"})
    write_files(tmp_path, {"a.py": new + "\n\ndef other():\n    return 1\n"})
    assert _gated(tmp_path, capsys) == {("a.py", "f")}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("a.py", "b c.py", {("b c.py", "ok")}),  # edited rename: only the edited lines
        ("tests/a.py", "app.py", {("app.py", "ok"), ("app.py", "run"), ("app.py", "<module>")}),
        ("a.txt", "app.py", {("app.py", "ok"), ("app.py", "run"), ("app.py", "<module>")}),
    ],
    ids=["plain", "from-excluded-dir", "from-unscanned-type"],
)
def test_base_renames(tmp_path, capsys, old, new, expected) -> None:
    _repo(tmp_path, {old: LEGACY})
    (tmp_path / old).rename(tmp_path / new)
    if new == "b c.py":
        write_files(tmp_path, {new: LEGACY.replace("return 1", "return 2")})
    assert _gated(tmp_path, capsys) == expected


def test_base_hunks_survive_binary_attributes_and_local_edits(tmp_path, capsys) -> None:
    _repo(tmp_path, {"a.py": "def ok():\n    return 1\n"})
    write_files(tmp_path, {".gitattributes": "*.py -diff\n", "new.py": "import os\n" + SHELL})
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "change")
    # uncommitted lines above shift the committed code; hunks must follow the file being scanned
    write_files(tmp_path, {"new.py": "import os\n\n\n\n\n\n" + SHELL})
    cli.main(
        ["check", str(tmp_path), "--base", "HEAD~1", "--format", "json", "--no-cache"]
        + ["--threshold=0"]
    )
    assert "run" in {f["function"] for f in json.loads(capsys.readouterr().out)["findings"]}


def test_changed_hunks_reports_new_edited_and_renamed_files(tmp_path) -> None:
    body = "".join(f"x{i} = {i}\n" for i in range(10))
    _repo(tmp_path, {"a.py": body, "old é.py": body + "y = 0\n", "gone.py": "z = 1\n"})
    write_files(tmp_path, {"a.py": body.replace("x4 = 4\n", "x4 = 40\n"), "n.py": "q = 1\n"})
    (tmp_path / "old é.py").rename(tmp_path / "new é.py")
    (tmp_path / "gone.py").unlink()
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "change")
    top = tmp_path.resolve()
    assert cli.changed_hunks(top, "HEAD~1") == {
        top / "a.py": [(5, 5)],
        top / "n.py": None,
        top / "new é.py": [],
    }
