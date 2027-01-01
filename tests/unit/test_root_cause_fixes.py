# Regression tests: clone buckets, FAS minimality, `.get` trigger and `check --base` hunk gating.
from __future__ import annotations

import json
import os
import random
import subprocess
import time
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
    records = cli._diff_records(tmp_path / "other", "HEAD~1")[0]
    assert [new for *_, new in records] == ["pkg/a.py"]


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
    assert _hunks(tmp_path) == {"a.py": [(1, 1)], "b.py": None}  # filtered: whole file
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


def test_partial_clone_diff_fetches_nothing_and_runs_no_remote_command(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _repo(repo, {"a.py": "x = 1\n"})
    write_files(repo, {"a.py": "x = 2\n"})
    _commit(repo)
    blob = subprocess.run(
        ["git", "rev-parse", "HEAD~1:a.py"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()  # missing, as in a blobless clone
    marker = tmp_path / "MARKER"
    for key, value in [
        ("core.repositoryformatversion", "1"),
        ("extensions.partialClone", "origin"),
        ("remote.origin.url", "ssh://example.invalid/r"),
        ("remote.origin.promisor", "true"),
        ("core.sshCommand", f"touch '{marker}'; false"),
        ("protocol.ssh.allow", "always"),
    ]:
        _git(repo, "config", key, value)
    with pytest.raises(RuntimeError):
        cli.changed_hunks(repo, "HEAD~1")
    assert not marker.exists()


def test_changed_hunks_runs_no_smudge_filter_or_hook(tmp_path) -> None:
    _repo(tmp_path, {"a.py": "x = 1\n"})
    write_files(tmp_path, {"a.py": "x = 2\n"})
    _commit(tmp_path)
    env = cli._inert_env(tmp_path)
    for key, value in [("core.hooksPath", os.devnull), ("protocol.allow", "never")]:
        got = subprocess.run(
            ["git", "config", "--get", key], cwd=tmp_path, env=env, capture_output=True, text=True
        )
        assert got.stdout.strip() == value
    _git(tmp_path, "config", "filter.e.smudge", "touch MARKER")
    env = cli._inert_env(tmp_path)
    got = subprocess.run(
        ["git", "config", "--get", "filter.e.smudge"], cwd=tmp_path, env=env, capture_output=True
    )
    assert got.stdout.strip() == b"" and env["GIT_NO_LAZY_FETCH"] == "1"


APP_IMPORTS = [
    ("app.py", "from conf import CMD\n\ndef f():\n    os.system(CMD)\n"),
    ("app.py", "from conf import CMD as C\n\ndef f():\n    os.system(C)\n"),
    ("app.py", "import conf\n\ndef f():\n    os.system(conf.CMD)\n"),
    ("app.py", "from conf import *\n\ndef f():\n    os.system(CMD)\n"),
    ("app.py", "from conf import CMD\nFULL = CMD + ' -l'\n\ndef f():\n    os.system(FULL)\n"),
    ("app.py", "from .conf import CMD\n\ndef f():\n    os.system(CMD)\n"),
    ("app.py", "from . import conf\n\ndef f():\n    os.system(conf.CMD)\n"),
]


@pytest.mark.parametrize(
    ("app", "code"),
    APP_IMPORTS,
    ids=["name", "alias", "module", "wildcard", "derived", "relative", "relative-module"],
)
def test_base_gates_cross_file_readers_of_a_changed_constant(tmp_path, capsys, app, code) -> None:
    other = "\n\ndef g():\n    return 1\n"
    _repo(tmp_path, {"conf.py": "CMD = 'ls'\nOK = 1\n", app: "import os\n" + code + other})
    write_files(tmp_path, {"conf.py": "CMD = 'rm'\nOK = 1\n"})
    assert _gated(tmp_path, capsys) == {("app.py", "f")}


@pytest.mark.parametrize(
    "files",
    [
        {"conf.js": "export const CMD = 'ls';\n",
         "app.js": "import { CMD } from './conf';\nfunction f() { exec(CMD); }\nfunction g() {}\n"},
        {"conf.go": "package a\nconst CMD = \"ls\"\n",
         "app.go": "package a\nfunc f() { run(CMD) }\nfunc g() {}\n"},
        {"conf.h": "#define CMD \"ls\"\n",
         "app.c": "#include \"conf.h\"\nvoid f() { system(CMD); }\nvoid g() {}\n"},
        {"conf.py": "CMD = 'ls'\n", "mid.py": "from conf import CMD\n\ndef h():\n    pass\n",
         "app.py": "from mid import CMD\n\ndef f():\n    os.system(CMD)\n\ndef g():\n    pass\n"},
    ],
    ids=["js", "go-package", "c-include", "re-export"],
)  # fmt: skip
def test_base_gates_imported_constants_in_other_languages(tmp_path, capsys, files) -> None:
    _repo(tmp_path, files)
    conf = next(iter(files))
    write_files(tmp_path, {conf: files[conf].replace("ls", "rm")})
    assert {f for _, f in _gated(tmp_path, capsys)} - {"<module>"} == {"f"}


# ── clone groups ──────────────────────────────────────────────────────────
def _body(name: str, lines: list[str]) -> ParsedFunction:
    src = f"def {name}(a, b, c):\n" + "".join(f"    {ln}\n" for ln in lines)
    return ParsedFunction(name, f"{name}.py", "python", name, 1, len(lines) + 1, src)


def _jaccard(a: ParsedFunction, b: ParsedFunction) -> float:
    def shingles(f: ParsedFunction) -> set[tuple[str, ...]]:
        t = ins._tokens(f.source_text)
        return {tuple(t[i : i + 5]) for i in range(len(t) - 4)}

    x, y = shingles(a), shingles(b)
    return len(x & y) / len(x | y)


def _line(rnd: random.Random) -> str:
    return " ".join(rnd.choice("+-*/%&|^<>.,:;?@") for _ in range(10))


def test_drifting_edits_do_not_chain_into_one_clone_group() -> None:
    rnd = random.Random(2)
    lines = [_line(rnd) for _ in range(60)]
    fns = []
    for k in range(60):  # each body is one edit away from the previous one, far from the first
        lines = list(lines)
        lines[k] = _line(rnd)
        fns.append(_body(f"f{k}", lines))
    assert _jaccard(fns[0], fns[1]) > 0.85 > 0.2 > _jaccard(fns[0], fns[-1])
    by_id = {f.id: f for f in fns}
    groups = ins.clones(fns)
    assert len(groups) > 1
    for g in groups:
        members = [by_id[m["function_id"]] for m in g["members"]]
        leader_scores = [min(_jaccard(a, b) for b in members if b is not a) for a in members]
        # the reported figure is the leader's lowest score, and it is a real one of at least 0.85
        assert g["similarity"] >= 0.85
        assert any(g["similarity"] == pytest.approx(x, abs=1e-4) for x in leader_scores)


def test_star_of_variants_is_one_group_led_by_its_centre() -> None:
    rnd = random.Random(3)
    centre = [_line(rnd) for _ in range(40)]
    spokes = []
    for k in range(6):
        lines = list(centre)
        for at in (6 * k + 1, 6 * k + 3):  # spokes differ from each other in four lines
            lines[at] = _line(rnd)
        spokes.append(_body(f"s{k}", lines))
    fns = [*spokes, _body("centre", centre)]  # the centre comes last on purpose
    assert all(_jaccard(fns[-1], s) >= 0.85 > _jaccard(spokes[0], spokes[1]) for s in spokes)
    (group,) = ins.clones(fns)
    assert len(group["members"]) == 7
    assert group["similarity"] == pytest.approx(min(_jaccard(fns[-1], s) for s in spokes), abs=1e-4)


@pytest.mark.timed
def test_nested_member_filter_handles_many_members_of_one_file() -> None:
    def fn(name: str, start: int, end: int) -> ParsedFunction:
        return ParsedFunction(name, "a.py", "python", name, start, end, "")

    outer, inner, twin, other = fn("o", 1, 9), fn("i", 2, 5), fn("t", 10, 12), fn("u", 10, 12)
    assert ins._without_containers([outer, inner, twin, other]) == [inner]
    many = [fn(str(i), 3 * i + 1, 3 * i + 2) for i in range(30_000)]
    started = time.process_time()
    assert len(ins._without_containers(many)) == 30_000
    assert time.process_time() - started < 2  # the pairwise version takes minutes


# ── round 4 ───────────────────────────────────────────────────────────────
def test_base_treats_a_filtered_path_as_wholly_changed(tmp_path, capsys) -> None:
    """With a fresh index git compares stored forms (LFS pointers) and never reads the file."""
    stored = tmp_path / "stored"
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    # a clean filter that stores a fixed-size stand-in, like an LFS pointer
    stand_in = f"tee '{stored}' | sha256sum"
    _git(repo, "config", "filter.stub.clean", stand_in)
    write_files(repo, {".gitattributes": "gen.py filter=stub\n", "gen.py": "x = 1\n" + SHELL})
    _commit(repo)
    write_files(repo, {"gen.py": "x = 1\n" + SHELL.replace("'c'", "'d'")})
    _commit(repo)
    time.sleep(1.1)  # so the index is not "racy" and git trusts its stat data
    _git(repo, "status", "-s")
    assert _hunks(repo) == {"gen.py": None}
    cli.main(
        ["check", str(repo), "--base", "HEAD~1", "--format", "json", "--no-cache", "--threshold=0"]
    )
    assert "run" in {f["function"] for f in json.loads(capsys.readouterr().out)["findings"]}


@pytest.mark.parametrize(
    "variable", ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_COMMON_DIR", "GIT_NAMESPACE"],
)  # fmt: skip
def test_inherited_repo_variables_do_not_redirect_git(tmp_path, monkeypatch, variable) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _repo(repo, {"a.py": "x = 1\n"})
    write_files(repo, {"a.py": "x = 2\n"})
    _commit(repo)
    monkeypatch.setenv(variable, str(tmp_path / "elsewhere"))
    assert variable not in cli._inert_env(repo)
    assert _hunks(repo) == {"a.py": [(1, 1)]}


@pytest.mark.parametrize(
    ("name", "code", "comment"),
    [
        ("a.py", "SEP = '__'\ndef f():\n    split(SEP)\n", "SEP = '__'  # separator\n"),
        ("a.js", "const SEP = '__';\nfunction f() { split(SEP); }\n", "const SEP = '__'; // s\n"),
        ("a.go", "package a\nconst SEP = \"__\"\nfunc f() { split(SEP) }\n",
         "const SEP = \"__\" // s\n"),
        ("a.c", "#define SEP \"__\"\nvoid f() { split(SEP); }\n", "#define SEP \"__\" /* s */\n"),
    ],
    ids=["python", "js", "go", "c"],
)  # fmt: skip
def test_base_comment_on_a_constant_gates_no_reader(tmp_path, capsys, name, code, comment) -> None:
    _repo(tmp_path, {name: code})
    old = next(ln for ln in code.splitlines(keepends=True) if "SEP" in ln)
    write_files(tmp_path, {name: code.replace(old, comment)})
    assert "f" not in {f for _, f in _gated(tmp_path, capsys)}


def test_base_removed_or_reordered_assignment_still_gates_readers(tmp_path, capsys) -> None:
    code = "X = 'a'\nX = 'b'\n\ndef f():\n    run(X)\n\ndef g():\n    pass\n"
    _repo(tmp_path, {"a.py": code})
    write_files(tmp_path, {"a.py": code.replace("X = 'a'\nX = 'b'\n", "X = 'b'\nX = 'a'\n")})
    assert {f for _, f in _gated(tmp_path, capsys)} - {"<module>"} == {"f"}


@pytest.mark.timed
def test_value_readers_parses_each_file_once_and_scales(tmp_path, monkeypatch) -> None:
    n = 1500
    paths = [tmp_path / f"m{k}.py" for k in range(n)]
    functions = []
    for k, path in enumerate(paths):
        deps = random.Random(k).sample(range(n), 5)
        total = " + ".join(f"C{d}" for d in deps)
        path.write_text(
            "".join(f"from m{d} import C{d}\n" for d in deps)
            + f"C{k} = {k} + {total}\n\ndef f{k}():\n    return C{k}\n"
        )
        functions += get_parser().parse_file(str(path))
    parser = get_parser()
    parsed: list[str] = []
    real = parser.module_bindings

    def counting(file_path: str, source: str):
        parsed.append(file_path)
        return real(file_path, source)

    monkeypatch.setattr(parser, "module_bindings", counting)
    changed: cli.Changes = {p: None for p in paths[::10]}
    started = time.process_time()
    readers = cli._value_readers(changed, functions, tmp_path, lambda _: None)
    assert time.process_time() - started < 20  # ~1 s; re-parsing per step took minutes
    assert len(readers) > n * 0.9
    assert len(parsed) == len(set(parsed)) == len({f.file_path for f in functions})


def test_clone_groups_do_not_depend_on_input_order() -> None:
    rnd = random.Random(1)
    fns = []
    for family in range(3):
        current = [_line(rnd) for _ in range(40)]
        for k in range(60):  # drift: who leads decides where the group boundaries fall
            current = list(current)
            current[rnd.randrange(40)] = _line(rnd)
            fns.append(_body(f"f{family}_{k}", current))
        fns.append(_body(f"twin{family}", current))
    expected = ins.clones(fns)
    for seed in range(4):
        shuffled = list(fns)
        random.Random(seed).shuffle(shuffled)
        assert ins.clones(shuffled) == expected


# ── round 5 ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("a.c", '#define CMD "ls /tmp/*.log"\nvoid run() { system(CMD); }\nvoid g() {}\n'),
        ("a.py", "CMDS = []\nCMDS.append('ls /tmp')\n\ndef run():\n    exec(CMDS)\n\ndef g():\n    pass\n"),
    ],
    ids=["unparsable-macro", "statement-outside-bindings"],
)  # fmt: skip
def test_base_gates_readers_when_the_parse_cannot_explain_a_change(
    tmp_path, capsys, name, code
) -> None:
    _repo(tmp_path, {name: code})
    write_files(tmp_path, {name: code.replace("ls /tmp", "rm /tmp")})
    assert {f for _, f in _gated(tmp_path, capsys)} - {"<module>"} == {"run"}


def test_base_standalone_comment_gates_no_reader(tmp_path, capsys) -> None:
    code = "CMD = 'ls'\n\n# run CMD\n\ndef run():\n    os.system(CMD)\n"
    _repo(tmp_path, {"a.py": code})
    write_files(tmp_path, {"a.py": code.replace("# run CMD", "# runs CMD")})
    assert _gated(tmp_path, capsys) == set()


def test_inherited_git_config_cannot_undo_the_overrides(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, {"a.py": "x = 1\n"})
    write_files(tmp_path, {"a.py": "x = 2\n"})
    _commit(tmp_path)
    marker = tmp_path / "MARKER"
    run = f"touch {marker}; cat"
    (tmp_path / ".git/info").mkdir(exist_ok=True)
    (tmp_path / ".git/info/attributes").write_text("*.py filter=e=v\n")
    monkeypatch.setenv(
        "GIT_CONFIG_PARAMETERS",
        f"'core.fsmonitor'='{run}' 'filter.e=v.clean'='{run}' 'user.name'='it'\\''s'",
    )
    write_files(tmp_path, {"a.py": "x = 30\n"})
    assert cli._git(tmp_path, "config", "--get", "core.fsmonitor") == "false"
    assert cli._git(tmp_path, "config", "--get", "user.name") == "it's"
    assert _hunks(tmp_path) == {"a.py": None}
    assert not marker.exists()


def test_safe_directory_from_the_caller_still_applies(tmp_path, monkeypatch) -> None:
    _repo(tmp_path, {"a.py": "x = 1\n"})
    write_files(tmp_path, {"a.py": "x = 2\n"})
    _commit(tmp_path)
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    with pytest.raises(RuntimeError, match="dubious ownership"):
        cli.changed_hunks(tmp_path, "HEAD~1")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'safe.directory'='*'")  # git -c safe.directory=*
    assert _hunks(tmp_path) == {"a.py": [(1, 1)]}


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("a.py", "C = []\nC.append(1)\n\ndef use():\n    C\n\ndef other(x):\n    x.append(2)\n"),
        ("a.js", "const C = [];\nC.push(1);\nfunction use() { C; }\nfunction other(x) { x.push(2); }\n"),
        ("a.go", "package a\nvar C T\nfunc init() { }\nvar _ = 0\n"),
        ("A.java", "class A {\n  static L C;\n  static { C.add(1); }\n  void use() { run(C); }\n  void other(L x) { x.add(2); }\n}\n"),
    ],
    ids=["python", "js", "go", "java"],
)  # fmt: skip
def test_base_member_names_do_not_gate_on_parsed_lines(tmp_path, capsys, name, code) -> None:
    if name == "a.go":  # Go has no module-level statements: check the parser's split instead
        module = get_parser().module_bindings(name, "package a\nvar C = x.Add\n")
        assert (2, "Add") in module.mentions and (2, "Add") not in module.bare
        return
    _repo(tmp_path, {name: code})
    write_files(tmp_path, {name: code.replace("(1)", "(3)")})
    assert {f for _, f in _gated(tmp_path, capsys)} - {"<module>"} == {"use"}


def test_base_keeps_every_word_of_a_line_that_does_not_parse(tmp_path, capsys) -> None:
    code = "C = []\nC.append(1) (\n\ndef other(x):\n    x.append(2)\n"
    _repo(tmp_path, {"a.py": code})
    write_files(tmp_path, {"a.py": code.replace("(1)", "(3)")})
    assert "other" in {f for _, f in _gated(tmp_path, capsys)}
