# Regression tests: clone buckets, FAS minimality, `.get` trigger and `check --base` hunk gating.
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from axiom import cli
from axiom.services import insights as ins
from axiom.services.ast_service import ParsedFunction, get_parser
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
    assert ins._prune_fas(n, [*edges, back], [*redundant, back]) == ([back], True)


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


def _hunks(root: Path) -> dict[str, list[tuple[int, int]] | None]:
    top = root.resolve()
    return {p.relative_to(top).as_posix(): r for p, r in cli.changed_hunks(root, "HEAD~1").items()}


def _commit(root: Path) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")


def test_base_symlink_cannot_hide_the_hunks_of_its_target(tmp_path, capsys) -> None:
    _repo(tmp_path, {"a.py": LEGACY, "b.py": "def b():\n    return 1\n"})
    (tmp_path / "z.py").symlink_to("b.py")
    _commit(tmp_path)
    (tmp_path / "z.py").unlink()
    (tmp_path / "z.py").symlink_to("a.py")
    write_files(tmp_path, {"a.py": LEGACY.replace("request.args['c']", "request.args['d']")})
    assert ("a.py", "run") in _gated(tmp_path, capsys)


def test_base_new_symlink_to_an_unscanned_file_is_new_code(tmp_path) -> None:
    _repo(tmp_path, {"payload.txt": "import os\n" + SHELL})
    (tmp_path / "z.py").symlink_to("payload.txt")
    _commit(tmp_path)
    assert _hunks(tmp_path) == {"payload.txt": None}


def test_base_symlink_replaced_by_a_file_is_gated(tmp_path, capsys) -> None:
    _repo(tmp_path, {"a.py": "def ok():\n    return 1\n"})
    (tmp_path / "z.py").symlink_to("a.py")
    _commit(tmp_path)
    (tmp_path / "z.py").unlink()
    write_files(tmp_path, {"z.py": "import os\n" + SHELL})
    assert ("z.py", "run") in _gated(tmp_path, capsys)


def test_base_loads_patches_of_scanned_sources_only(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, {"a.py": "x = 1\n", "blob.bin": "0\n" * 1000, "[a].py": "y = 1\n"})
    write_files(tmp_path, {"blob.bin": "1\n" * 1000, "[a].py": "y = 2\n"})
    _commit(tmp_path)
    seen: list[str] = []
    real = cli._git

    def spy(root: Path, *args: str, **kw):
        out = real(root, *args, **kw)
        if "--patch" in args:
            seen.append(out)
        return out

    monkeypatch.setattr(cli, "_git", spy)
    assert _hunks(tmp_path) == {"blob.bin": [], "[a].py": [(1, 1)]}
    assert seen and not any("blob.bin" in out for out in seen)


@pytest.mark.parametrize("sub", [False, True])
def test_base_ignores_diff_relative(tmp_path, capsys, sub) -> None:
    _repo(tmp_path, {"pkg/a.py": LEGACY, "other/b.py": "x = 1\n"})
    _git(tmp_path, "config", "diff.relative", "true")
    write_files(tmp_path, {"pkg/a.py": LEGACY.replace("return 1", "return 2")})
    _commit(tmp_path)
    root = tmp_path / ("other/.." if sub else "pkg")
    cli.main(
        ["check", str(root), "--base", "HEAD~1", "--format", "json", "--no-cache", "--threshold=0"]
    )
    assert "ok" in {f["function"] for f in json.loads(capsys.readouterr().out)["findings"]}
    assert cli._changed_files(tmp_path / "other", "HEAD~1")[0] == {
        (tmp_path / "pkg/a.py").resolve()
    }


def test_changed_hunks_runs_no_command_from_the_repo_config(tmp_path) -> None:
    _repo(tmp_path, {"a.py": "x = 1\n", "b.py": "y = 1\n"})
    write_files(tmp_path, {"a.py": "x = 2\n", "b.py": "y = 2\n"})
    _commit(tmp_path)
    marker = tmp_path / "MARKER"
    run = f"touch '{marker}'; cat"
    for key in ("diff.external", "diff.evil.textconv", "diff.evil.command", "filter.e=v.clean"):
        with (tmp_path / ".git/config").open("a") as fh:
            section, name = key.rsplit(".", 1)
            head, _, driver = section.partition(".")
            quoted = f' "{driver}"' if driver else ""
            fh.write(f'[{head}{quoted}]\n\t{name} = "{run}"\n')
    (tmp_path / ".git/info").mkdir(exist_ok=True)
    (tmp_path / ".git/info/attributes").write_text("a.py diff=evil\nb.py filter=e=v\n")
    write_files(tmp_path, {"a.py": "x = 30\n", "b.py": "y = 30\n"})  # worktree reads filter
    assert _hunks(tmp_path) == {"a.py": [(1, 1)], "b.py": [(1, 1)]}
    assert not marker.exists()


def test_base_gates_from_the_first_decorator_line(tmp_path, capsys) -> None:
    cases = {
        "a.py": "@route('/a')\n# why\n\ndef f(x):\n    return x\n",
        "a.ts": "class C {\n  @Get('/a')\n  // why\n\n  f(x: number) {\n    return x;\n  }\n}\n",
        "a.rs": '#[get("/a")]\n// why\n\nfn f(x: u8) -> u8 {\n    x\n}\n',
    }
    _repo(tmp_path, cases)
    write_files(tmp_path, {n: c.replace("/a", "/b") for n, c in cases.items()})
    assert _gated(tmp_path, capsys) == {("a.py", "f"), ("a.ts", "f"), ("a.rs", "f")}


@pytest.mark.parametrize(
    ("path", "source", "decorator", "line"),
    [
        ("a.ts", "class C {\n  @Get('/a')\n  @Auth\n  f() {}\n}\n", "@Get('/a')", 2),
        ("a.ts", "class C {\n  @On('x')\n  f = () => 1;\n}\n", "@On('x')", 2),
        ("a.rs", "#[tokio::main]\n/// doc\nasync fn f() {}\n", "#[tokio::main]", 1),
        ("A.java", "class A {\n  @Override\n  public void f() {}\n}\n", "@Override", 2),
    ],
    ids=["ts-method", "ts-field", "rust", "java"],
)
def test_parser_records_decorators(path, source, decorator, line) -> None:
    (fn,) = get_parser().parse_file(path, source)
    assert (fn.decorators[0], fn.decorator_line) == (decorator, line)
    assert ParsedFunction.from_dict(fn.to_dict()).decorator_line == line


@pytest.mark.parametrize(
    ("name", "code", "reader"),
    [
        ("a.py", "CMD = 'ls'\nFULL = CMD + ' -l'\ndef f():\n    os.system(FULL)\ndef g():\n    pass\n", "f"),
        ("a.js", "const CMD = 'ls';\nfunction f() { exec(CMD); }\nfunction g() {}\n", "f"),
        ("a.go", "package a\nconst CMD = \"ls\"\nfunc f() { run(CMD) }\nfunc g() {}\n", "f"),
        ("a.c", "#define CMD \"ls\"\nvoid f() { system(CMD); }\nvoid g() {}\n", "f"),
        ("a.rs", "const CMD: &str = \"ls\";\nfn f() { run(CMD); }\nfn g() {}\n", "f"),
        ("A.java", "class A {\n  static String CMD = \"ls\";\n  void f() { run(CMD); }\n  void g() {}\n}\n", "f"),
    ],
    ids=["python", "js", "go", "c", "rust", "java"],
)  # fmt: skip
def test_base_gates_readers_of_a_changed_module_value(tmp_path, capsys, name, code, reader) -> None:
    _repo(tmp_path, {name: code})
    write_files(tmp_path, {name: code.replace('"ls"', '"rm"').replace("'ls'", "'rm'")})
    assert {f for _, f in _gated(tmp_path, capsys)} - {"<module>"} == {reader}


def test_truncated_cycle_minimisation_is_reported(monkeypatch) -> None:
    monkeypatch.setattr(ins, "_PRUNE_BUDGET", 0)
    edges = [(0, 1, 1.0), (1, 2, 1.0), (0, 2, 1.0), (2, 0, 0.5)]
    fas, minimal = ins._prune_fas(3, edges, [(0, 2, 1.0), (2, 0, 0.5)])
    assert not minimal and fas == [(2, 0, 0.5)]  # left unexamined
    assert "too large to minimise" in cli._cycle_text(
        {"example_path": ["a", "b", "a"], "break_suggestions": [], "minimal": False}
    )
