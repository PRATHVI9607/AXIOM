# Regression tests for the v2.1.2 analysis-engine review findings (one test per finding).
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from axiom import cli
from axiom.services import insights as ins
from axiom.services.ast_service import ParsedFunction, collect_source_files, function_id, get_parser
from axiom.services.credentials import SECRET_MATCHER
from axiom.services.gnn_service import get_gnn
from axiom.services.patch_service import PatchGenerator

GEN = PatchGenerator()


def _write(root: Path, files: dict[str, str]) -> None:
    for name, src in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")


def _check(root: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> dict:
    cli.main(["check", str(root), "--format", "json", "--no-cache", "--threshold", "0", *flags])
    return json.loads(capsys.readouterr().out)


def _risk(report: dict) -> dict[str, tuple[float, list[str]]]:
    return {f["function"]: (f["risk"], f["signals"]) for f in report["findings"]}


@pytest.mark.parametrize(
    ("name", "first", "second"),
    [
        (
            "a.js",
            "const {exec} = require('child_process');\nfunction run(req, res) { ",
            "exec('ls ' + req.query.dir); }\n",
        ),
        (
            "a.go",
            'package main\nimport "os/exec"\nfunc run(x string) { ',
            'exec.Command("sh", "-c", x) }\n',
        ),
    ],
)
def test_non_python_sink_checks_every_call_site(tmp_path, capsys, name, first, second) -> None:
    """A constant call placed before the tainted one must not lower the function's risk."""
    const = "exec('date'); " if name.endswith(".js") else 'exec.Command("ls"); '
    _write(tmp_path / "only", {name: first + second})
    _write(tmp_path / "both", {name: first + const + second})
    only = _risk(_check(tmp_path / "only", capsys))["run"][0]
    both = _risk(_check(tmp_path / "both", capsys))["run"][0]
    assert both >= only > 0.4


@pytest.mark.parametrize(
    ("name", "src"),
    [
        ("a.py", "def save(err):\n    raise RuntimeError('Update failed: %s' % err)\n"),
        ("b.js", "function f(err) { throw new Error('Update failed: ' + err) }\n"),
        ("c.py", "def pick(n):\n    return 'Select an option ' + str(n)\n"),
    ],
)
def test_english_messages_are_not_sql(tmp_path, capsys, name, src) -> None:
    _write(tmp_path, {name: src})
    for _, signals in _risk(_check(tmp_path, capsys)).values():
        assert "sql_concat" not in signals and "sql_format" not in signals


def test_non_ascii_changed_file_is_gated(tmp_path, capsys) -> None:
    """git quotes non-ASCII paths by default; the changed file must still be in scope."""

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    _write(tmp_path, {"plain.py": "def ok():\n    return 1\n"})
    git("add", ".")
    git("commit", "-qm", "base")
    _write(tmp_path, {"vüe.py": "import os\ndef run(request):\n    os.system(request.args['c'])\n"})
    git("add", ".")
    git("commit", "-qm", "change")
    report = _check(tmp_path, capsys, "--base", "HEAD~1")
    assert any(f["file"] == "vüe.py" and f["risk"] >= 0.7 for f in report["findings"])


def test_long_line_python_file_is_scanned(tmp_path, capsys) -> None:
    """The minified-bundle heuristic applies to JS only; a long comment never hides a .py file."""
    _write(
        tmp_path,
        {
            "a.py": "# "
            + "x" * 2001
            + "\nimport os\ndef v(request):\n    os.system(request.args['c'])\n"
        },
    )
    report = _check(tmp_path, capsys)
    assert report["files_scanned"] == 1 and _risk(report)["v"][0] >= 0.7


def test_skipped_bundle_is_reported(tmp_path, capsys) -> None:
    _write(tmp_path, {"app.min.js": "var a=1;" * 400 + "\n", "ok.py": "def f():\n    return 1\n"})
    report = _check(tmp_path, capsys)
    assert report["skipped_vendored"] == 1 and report["skipped_vendored_files"] == ["app.min.js"]


def _cand(code: str, pattern: str):  # type: ignore[no-untyped-def]
    return next(c for c in GEN.generate(code) if c.pattern == pattern)


def test_shell_patch_refuses_executable_keyword() -> None:
    code = 'import subprocess\ndef f(x):\n    subprocess.run(f"ls {x}", shell=True, executable="/bin/bash")\n'
    assert not _cand(code, "command_injection").verified


def test_executescript_is_detection_only() -> None:
    code = "def f(c, n):\n    c.executescript(\"SELECT * FROM u WHERE n='%s'\" % n)\n"
    assert not _cand(code, "sql_injection").verified


def test_credentials_patch_fails_closed() -> None:
    fake = (
        "sk_" + "live_" + "51HxQabcdEFGHijklMNOPqrst"
    )  # built at runtime: no secret-shaped literal
    c = _cand(f'API_TOKEN = "{fake}"\n', "hardcoded_credentials")
    assert 'os.environ["API_TOKEN"]' in c.patched_file and ".get(" not in c.patched_file


def test_shell_patch_keeps_each_value_one_argument() -> None:
    c = _cand(
        'import subprocess\ndef f(x):\n    subprocess.run(f"ls {x}", shell=True)\n',
        "command_injection",
    )
    assert c.verified and "['ls', str(x)]" in c.patched_file and "shlex" not in c.patched_file
    compile(c.patched_file, "x", "exec")


def _pf(
    name: str, file: str, calls: list[str], imports: dict[str, str] | None = None
) -> ParsedFunction:
    return ParsedFunction(
        id=function_id(file, name, 0), file_path=file, language="python", function_name=name,
        start_line=1, end_line=3, source_text="def x():\n    return 1", calls=calls,
        qualified_name=name, call_refs=[[c, ""] for c in calls], imports=imports or {},
    )  # fmt: skip


def test_python_bare_call_needs_an_import_to_cross_files() -> None:
    target = _pf("open", "pkg/storage.py", [])
    caller = _pf("read", "app.py", ["open"])
    assert get_gnn().build_graph([caller, target]).edges == []
    imported = _pf("read", "app.py", ["open"], {"open": "pkg.storage.open"})
    assert len(get_gnn().build_graph([imported, target]).edges) == 1


def test_reference_in_a_file_without_functions_keeps_code_alive(tmp_path) -> None:
    _write(
        tmp_path,
        {
            "dj/urls.py": "from . import views\nurlpatterns = [path('about/', views.about)]\n",
            "dj/views.py": "def about(request):\n    return 1\n",
        },
    )
    fns = [f for p in collect_source_files(str(tmp_path)) for f in get_parser().parse_file(p)]
    dead = ins.dead_code(get_gnn().build_graph(fns), fns, root=str(tmp_path))
    # referenced by name in urls.py: at most "low" (hidden by default), never medium/high
    assert all(d["confidence"] == "low" for d in dead if d["name"] == "about")


def test_secret_matcher_is_linear_on_identifier_runs() -> None:
    t = time.perf_counter()
    SECRET_MATCHER.search(" " * 4000 + "secret_" * 6000)
    assert time.perf_counter() - t < 0.5


@pytest.mark.parametrize(
    ("code", "lang"),
    [
        ("x = 1\n" + "exec(" * 30000 + "\n", "javascript"),
        ("def f(:\n" + "open(" * 30000 + "\n", "python"),
    ],
)
def test_line_rules_are_linear_on_long_lines(code: str, lang: str) -> None:
    t = time.perf_counter()
    GEN.generate(code, language=lang)
    assert time.perf_counter() - t < 3


def test_module_level_sql_constant_is_tracked(tmp_path, capsys) -> None:
    _write(
        tmp_path,
        {
            "a.py": 'Q = "SELECT * FROM u WHERE n=%s"\nT = "SELECT * FROM u WHERE n={}"\n'
            "def f(c, request):\n    return c.execute(Q % request.args['n'])\n"
            "def g(c, request):\n    return c.execute(T.format(request.args['n']))\n"
            "def h(c):\n    return c.execute(Q % 'fixed')\n"
        },
    )
    r = _risk(_check(tmp_path, capsys))
    assert r["f"][0] >= 0.7 and r["g"][0] >= 0.7 and r["h"][0] < 0.7
    assert "ssti" not in r["g"][1]


@pytest.mark.parametrize(
    ("name", "src"),
    [
        (
            "a.py",
            "def f(c, table, x):\n    c.execute('DELETE FROM ' + table + ' WHERE id = ' + x)\n",
        ),
        (
            "b.py",
            "def f(c, table, v):\n    c.execute('UPDATE ' + table + \" SET a='\" + v + \"'\")\n",
        ),
        (
            "c.py",
            "def f(c, t, v):\n    c.execute('INSERT INTO ' + t + \" VALUES ('\" + v + \"')\")\n",
        ),
        ("d.py", "def f(c, t, x):\n    c.execute(f'DELETE FROM {t} WHERE id={x}')\n"),
        ("e.py", "def f(c, v):\n    c.execute(\"INSERT OR REPLACE INTO kv VALUES ('%s')\" % v)\n"),
        (
            "g.py",
            "def f(c, x):\n    c.execute('SELECT "
            + ", ".join(f"col{i}" for i in range(30))
            + " FROM t WHERE id=' + x)\n",
        ),
        (
            "h.js",
            "function f(db, table, id) { db.query('UPDATE ' + table + ' SET a = 1 WHERE id = ' + id) }\n",
        ),
        (
            "i.js",
            "function f(db, cols, id) { db.query('SELECT ' + cols + ' FROM t WHERE id = ' + id) }\n",
        ),
    ],
)
def test_concatenated_sql_is_still_sql(tmp_path, capsys, name, src) -> None:
    """Regression: the SQL-shape rule must see keywords split across concatenated literals."""
    _write(tmp_path, {name: src})
    signals = _risk(_check(tmp_path, capsys))["f"][1]
    assert {"sql_concat", "sql_format"} & set(signals), signals


def test_sql_shape_does_not_cross_string_literals(tmp_path, capsys) -> None:
    src = (
        "function f(el) {\n  if (el.type === 'select') {\n"
        "    return Array.from(el.options).map(o => `${o.value}`)\n  }\n}\n"
    )
    _write(tmp_path, {"a.js": src})
    for _, signals in _risk(_check(tmp_path, capsys)).values():
        assert "sql_concat" not in signals


def test_sql_shape_regex_is_fast_on_repeated_keywords(tmp_path, capsys) -> None:
    _write(tmp_path, {"a.js": "const s = `select " + "from " * 50000 + "`;\n"})
    t = time.perf_counter()
    _check(tmp_path, capsys)
    assert time.perf_counter() - t < 3


@pytest.mark.parametrize(
    "src",
    [
        "import os\ndef f(x):\n    os.system(f'{x}')\n",
        "import os\ndef f(editor, path):\n    os.system(f'{editor} {path}')\n",
    ],
)
def test_shell_patch_refuses_a_program_taken_from_a_value(src: str) -> None:
    cands = [c for c in GEN.generate(src) if c.pattern == "command_injection"]
    assert cands and not any(c.verified for c in cands)


def test_non_utf8_changed_file_does_not_crash(tmp_path, capsys) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    _write(tmp_path, {"plain.py": "def ok():\n    return 1\n"})
    git("add", ".")
    git("commit", "-qm", "base")
    bad = Path(os.fsdecode(bytes(tmp_path) + b"/caf\xe9.py"))
    bad.write_text("import os\ndef run(request):\n    os.system(request.args['c'])\n")
    git("add", ".")
    git("commit", "-qm", "change")
    report = _check(tmp_path, capsys, "--base", "HEAD~1")
    assert any(f["risk"] >= 0.7 for f in report["findings"])


def test_sql_split_across_adjacent_literals(tmp_path, capsys) -> None:
    src = (
        "def f(c, request):\n    t = request.args['t']\n"
        "    c.execute(f'SELECT {t} '\n              f'FROM users WHERE x = 1')\n"
    )
    _write(tmp_path, {"a.py": src})
    assert _risk(_check(tmp_path, capsys))["f"][0] >= 0.7
