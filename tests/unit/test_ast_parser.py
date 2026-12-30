"""Parser tests per language using tests/fixtures (tree-sitter)."""

from pathlib import Path

import pytest

from axiom.services.ast_service import (
    ASTParser,
    ParsedFunction,
    ParseError,
    collect_source_files,
    content_hash,
    detect_language,
    function_id,
    get_parser,
)
from axiom.workers.analysis_worker import AnalysisWorker

FIX = Path(__file__).resolve().parent.parent / "fixtures"


def parse(name: str) -> dict[str, ParsedFunction]:
    fns = get_parser().parse_file(str(FIX / name))
    return {
        f.qualified_name
        + (f"#{i}" if sum(g.qualified_name == f.qualified_name for g in fns) > 1 else ""): f
        for i, f in enumerate(fns)
    }


def calls(f: ParsedFunction) -> set[tuple[str, str]]:
    return {(n, r) for n, r in f.call_refs}


def test_detect_language():
    assert detect_language("x.py") == "python"
    assert detect_language("x.tsx") == "typescript"
    assert detect_language("x.rs") == "rust"
    assert detect_language("X.java") == "java"
    assert detect_language("README.md") is None


def test_python_names_calls_imports():
    fns = parse("sample.py")
    assert {"top", "helper", "Service.run", "Service.step", "Service.step.inner"} <= set(fns)
    run = fns["Service.run"]
    assert run.class_name == "Service" and run.function_name == "run"
    assert (
        ("step", "self") in calls(run)
        and ("clean", "uh") in calls(run)
        and ("top", "") in calls(run)
    )
    assert run.imports["uh"] == "utils.helpers" and run.imports["baz"] == "pkg.mod.bar"
    assert "step" in run.calls


def test_duplicate_names_get_distinct_ordinals():
    fns = get_parser().parse_file(str(FIX / "sample.py"))
    dups = [f for f in fns if f.qualified_name == "dup"]
    assert len(dups) == 2 and dups[0].id != dups[1].id
    assert dups[0].start_line < dups[1].start_line
    assert dups[0].id == function_id(str(FIX / "sample.py"), "dup", 0)
    assert dups[1].id == function_id(str(FIX / "sample.py"), "dup", 1)


def test_ids_stable_across_line_shifts():
    src = "def a():\n    return 1\n\ndef b():\n    return a()\n"
    p = get_parser()
    one = {f.function_name: f.id for f in p.parse_file("m.py", src)}
    two = {f.function_name: f.id for f in p.parse_file("m.py", "# c\n\n\n" + src)}
    assert one == two and len(one) == 2


def test_javascript_arrows_methods_imports():
    fns = parse("sample.js")
    assert {"plain", "arrow", "method", "Widget.render", "Widget.handler", "helperOf"} <= set(fns)
    assert ("helperOf", "") in calls(fns["arrow"])  # anonymous callback calls roll up to arrow
    assert ("update", "this") in calls(fns["Widget.render"])
    assert fns["plain"].imports["fu"] == ".api.users.fetchUser"
    assert fns["plain"].imports["lodash"] == "lodash"


def test_typescript_and_tsx():
    ts = parse("sample.ts")
    assert {"Repo.find", "Repo.load", "build"} <= set(ts)
    assert ("Repo", "new") in calls(ts["build"])
    tsx = parse("sample.tsx")
    assert {"Button", "Card", "track"} <= set(tsx)  # JSX would break the plain TS grammar
    assert ("track", "") in calls(tsx["Button.onClick"])


def test_go_receiver_qualified():
    fns = parse("sample.go")
    assert {"Server.Start", "Server.handle", "main"} <= set(fns)
    assert fns["Server.Start"].class_name == "Server"
    assert fns["Server.Start"].imports["str"] == "strings"


def test_cpp_names():
    fns = parse("sample.cpp")
    assert {"app.Widget.Widget", "app.Widget.~Widget", "app.Widget.size", "Foo.bar", "baz"} <= set(
        fns
    )
    assert any(k.endswith("operator==") for k in fns)
    assert fns["Foo.bar"].function_name == "bar" and fns["Foo.bar"].class_name == "Foo"
    assert ("run", "helper") in calls(fns["Foo.bar"])


def test_rust_impl_methods():
    fns = parse("sample.rs")
    assert {"Engine.new", "Engine.run", "Engine.step", "main"} <= set(fns)
    assert ("step", "self") in calls(fns["Engine.run"])
    assert fns["Engine.run"].imports["helper"] == "crate.util.helper"


def test_java_methods_and_constructors():
    fns = parse("Sample.java")
    assert {"Sample.Sample", "Sample.init", "Sample.name", "Sample.helper"} <= set(fns)
    assert ("trim", "Strings") in calls(fns["Sample.name"])


def test_roundtrip_to_from_dict():
    for f in get_parser().parse_file(str(FIX / "sample.py")):
        g = ParsedFunction.from_dict(f.to_dict())
        assert g == f and g.source_text == f.source_text


def test_content_hash_changes_with_text():
    assert content_hash("a") != content_hash("b")


def test_never_raises_on_bad_input(tmp_path):
    p = get_parser()
    assert p.parse_file("empty.py", "") == []
    assert p.parse_file("notes.txt", "hello") == []
    with pytest.raises(ParseError):  # a read failure is not an empty file
        p.parse_file(str(tmp_path / "missing.py"))
    assert isinstance(p.parse_file("x.py", "def (:\n\x00\ud800 ((("), list)
    bad = tmp_path / "b.py"
    bad.write_bytes(b"def ok():\n    return '\xff\xfe'\n")
    assert [f.function_name for f in p.parse_file(str(bad))] == ["ok"]
    big = tmp_path / "big.py"
    big.write_text("x = 1\n" * 300_000)
    assert p.parse_file(str(big)) == []


def test_missing_grammar_is_a_parse_error(monkeypatch) -> None:
    """Every grammar is a hard dependency: a broken install must not guess units by regex."""
    import sys

    monkeypatch.setitem(sys.modules, "tree_sitter_python", None)
    with pytest.raises(ParseError, match="tree_sitter_python"):
        ASTParser().parse_file("m.py", "def f():\n    g()\n")


@pytest.mark.parametrize(
    "name",
    [
        "sample.py",
        "sample.js",
        "sample.ts",
        "sample.tsx",
        "sample.go",
        "sample.cpp",
        "sample.rs",
        "Sample.java",
    ],
)
def test_all_fixtures_parse(name):
    assert parse(name)


def test_python_decorators_recorded_and_roundtrip() -> None:
    from axiom.services.ast_service import ParsedFunction, get_parser

    src = "@app.route('/x')\ndef view(cmd):\n    return cmd\n"
    fn = get_parser().parse_file("a.py", source=src)[0]
    assert fn.decorators == ["@app.route('/x')"]
    assert ParsedFunction.from_dict(fn.to_dict()).decorators == fn.decorators


def test_licensed_first_party_js_not_vendored(tmp_path) -> None:
    from axiom.services.ast_service import looks_vendored

    body = "/* @license MIT */\nconst cp = require('child_process');\ncp.exec(req.query.cmd);\n"
    p = tmp_path / "server.js"
    p.write_text(body)
    assert not looks_vendored(p, "src/server.js", len(body))
    mini = "/*! lib v1 */\n" + "x=1;" * 500
    p.write_text(mini)
    assert looks_vendored(p, "src/lib.js", len(mini))


def test_module_level_lambdas_are_named_helpers(tmp_path):
    p = tmp_path / "m.py"
    p.write_text(
        "F = lambda u: fetch(u)\nA, G = 1, lambda: go()\nK = (lambda u: k(u))\n"
        "B, H = (2, lambda: h())\nx = 1, lambda u: u\n\n"
        "def outer(xs):\n    k = lambda x: helper(x)\n    return sorted(xs, key=k)\n"
    )
    fns = {f.function_name: f for f in get_parser().parse_file(str(p))}
    assert set(fns) == {"F", "G", "K", "H", "outer"}  # a lambda inside a function stays inside
    assert "helper" in fns["outer"].calls and "fetch" in fns["F"].calls


def test_c_macro_call_before_function_keeps_the_real_name(tmp_path: Path) -> None:
    """Regression: `BPF_HASH(m, k, v, 4096);` swallowed the next header, naming it BPF_HASH."""
    src = (
        "BPF_HASH(sys_hist, struct key_t, u64, 4096);\n\n"
        "static inline u32 category(long nr) {\n  switch (nr) { case 1: return 1; }\n"
        "  return 0;\n}\n"
    )
    for name, start in (("t.bpf.c", 3), ("t.h", 3)):
        (tmp_path / name).write_text(src)
        fns = get_parser().parse_file(str(tmp_path / name))
        assert [(f.function_name, f.start_line) for f in fns] == [("category", start)]


def test_c_uses_c_grammar_and_h_stays_cpp(tmp_path: Path) -> None:
    src = (
        '#include "util/str.h"\n'
        "static void copy(char *class, const char *new) {\n"
        "    strcpy(class, new);\n"
        "    ops->run(class);\n"
        "}\n"
    )
    (tmp_path / "a.c").write_text(src)
    (tmp_path / "a.h").write_text("int f(void) { return 0; }\n")
    (fn,) = get_parser().parse_file(str(tmp_path / "a.c"))
    assert (fn.language, fn.function_name, fn.start_line, fn.end_line) == ("c", "copy", 2, 5)
    assert fn.calls == ["strcpy", "run"]
    assert fn.imports == {"str": "util.str"}
    assert get_parser().parse_file(str(tmp_path / "a.h"))[0].language == "cpp"


def test_c_macro_definition_bodies_are_units() -> None:
    path = Path(__file__).parents[2] / "axiom/ebpf/syscall_tracer.bpf.c"
    fns = get_parser().parse_file(str(path))
    lines = path.read_text().splitlines()
    probes = [f"TRACEPOINT_PROBE(syscalls, sys_enter_{n})" for n in ("openat", "execve")]
    probes += [f"TRACEPOINT_PROBE(syscalls, sys_enter_{n})" for n in ("connect", "setuid")]
    assert [f.function_name for f in fns] == [
        "in_scope",
        "fill_common",
        *probes,
        "syscall_category",
        "TRACEPOINT_PROBE(raw_syscalls, sys_enter)",
    ]
    for f in fns:  # every unit starts on its real header line
        assert f.function_name.split("(")[0] + "(" in lines[f.start_line - 1]
        assert f.source_text.startswith(lines[f.start_line - 1])
    assert "fill_common" in fns[2].calls
    assert not any(c.startswith("TRACEPOINT_PROBE") for c in fns[2].calls)


@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("macro_before.c", [("get_name", 3)]),
        ("macro_before_two.c", [("get_name", 4)]),
        ("macro_before.h", [("get_name", 3)]),
        ("attr_macro.c", [("check_msg", 1)]),
        ("define_between_else.c", [("g", 1)]),
        ("define_split_blocks.c", [("g", 1), ("h", 14)]),
        ("pp_else_if.c", [("g", 1)]),
        ("knr.c", [("MAIN", 1)]),
    ],
)
def test_c_real_world_recovery(fixture: str, expected: list[tuple[str, int]]) -> None:
    fns = get_parser().parse_file(str(FIX / "c" / fixture))
    assert [(f.function_name, f.start_line) for f in fns] == expected
    if fixture == "define_between_else.c":
        assert fns[0].calls == ["x", "strncmp", "y"]


# name, start line and calls of every unit; each file is a reviewer repro against real C
_C_REPROS: dict[str, list[tuple[str, int, list[str]]]] = {
    "ifdef_head.c": [("f", 2, ["FOO", "g"]), ("k", 10, ["h"])],
    "ifdef_head_clean.c": [("f", 2, ["g"]), ("k", 9, ["h"])],
    "ifdef_head_real.c": [("f", 2, ["g"])],
    "macro_without_semicolon.c": [
        ("set", 1, ["GET_NUMERIC_TYPE", "apply"]),
        ("get", 13, ["GET_NUMERIC_TYPE", "format", "memory", "plain", "make"]),
    ],
    "brace_at_column0.c": [("destroy", 1, ["release", "finish"])],
    "neighbour_swallowed.c": [
        ("get_flag", 1, ["one"]),
        ("get_symbol_name", 9, ["two"]),
        ("match_export_symbol", 14, ["three"]),
    ],
    "split_while.c": [("reject", 1, ["next_ref", "dict_next", "check", "assert", "failed"])],
    "loop_macro.c": [("merge", 1, ["for_each_marker", "shift"])],
    "cplusplus_arms.c": [("input", 4, ["next"])],
    "adj.cpp": [("get_name", 2, ["h"])],
    "after_brace_nosemi.c": [("get_name", 1, ["h"])],
    "attr_newline.c": [("check_msg", 1, ["h"])],
    "bare_macro_switch.c": [("destroy", 1, ["release"])],
    "camel.c": [("get_name", 5, ["h"])],
    "cls.cpp": [("get_name", 3, ["h"])],
    "col0_in_body.c": [("foo", 2, ["b", "LOG_CALL", "c"]), ("get_name", 8, ["h"])],
    "col0call.c": [("TRACEPOINT_PROBE(sched, sched_switch)", 1, []), ("f", 3, ["a", "DEBUG"])],
    "col0call_noerr.c": [("f", 1, ["a", "DEBUG"])],
    "comment_hdr.c": [("TRACEPOINT_PROBE(sched, sched_switch)", 2, ["helper"])],
    "dupname.c": [
        ("TRACEPOINT_PROBE(sched, sched_switch)", 1, ["h"]),
        ("TRACEPOINT_PROBE(sched, sched_switch)", 5, ["h"]),
    ],
    "externc.h": [("get_name", 3, ["h"])],
    "gnu_attr.c": [("check_msg", 1, ["h"])],
    "ifdef_ind.c": [("f", 4, ["g"])],
    "ind_ifdef.c": [("get_name", 5, ["h"])],
    "indented_comment.c": [("get_name", 3, ["h"])],
    "lower.c": [("get_name", 2, ["h"])],
    "lower.cpp": [("get_name", 2, ["h"])],
    "ns.cpp": [("f", 3, ["g"])],
    "ns_col0.cpp": [("get_name", 3, ["h"])],
    "ns_main.cpp": [("f", 2, ["g"])],
    "split_expr.c": [("canonicalize_path", 1, ["keep"])],
    "stack.c": [("load_certs", 2, ["parse"])],
    "tc2.c": [("get_name", 2, ["h"])],
    "trailing_comment.c": [("get_name", 3, ["h"])],
    "xmacro.c": [("f", 6, ["g"])],
}


@pytest.mark.parametrize("fixture", sorted(_C_REPROS))
def test_c_recovery_repros(fixture: str) -> None:
    fns = get_parser().parse_file(str(FIX / "c" / fixture))
    assert [(f.function_name, f.start_line, f.calls) for f in fns] == _C_REPROS[fixture]


@pytest.mark.xfail(
    strict=True, reason="tree-sitter does not preprocess: both #if arms open a brace"
)
def test_c_braces_split_across_ifdef_arms() -> None:
    assert [f.function_name for f in get_parser().parse_file(str(FIX / "c/ifdef_braces.c"))] == [
        "g"
    ]


@pytest.mark.xfail(strict=True, reason="K&R definition with implicit int: neither grammar reads it")
def test_c_knr_implicit_int_definition() -> None:
    assert [f.function_name for f in get_parser().parse_file(str(FIX / "c/knr_upper.c"))] == [
        "MAIN"
    ]


def test_c_family_language_filter_and_stable_macro_ids(tmp_path: Path) -> None:
    for name in ("a.c", "b.h", "c.py"):
        (tmp_path / name).write_text("int f(void) { return 0; }\n")
    both = [str(tmp_path / "a.c"), str(tmp_path / "b.h")]
    for lang in ("c", "cpp"):
        assert collect_source_files(str(tmp_path), [lang]) == both
    one, two = "P(a, x) {\n  f();\n}\n", "P(a, y)\n{\n  g();\n}\n"
    ids = [
        {f.function_name: f.id for f in get_parser().parse_file("m.c", src)}
        for src in (one + two, two + one)
    ]
    assert ids[0] == ids[1] and sorted(ids[0]) == ["P(a, x)", "P(a, y)"]


def test_internal_parser_failure_raises_and_worker_keeps_what_it_had(tmp_path, monkeypatch):
    src = tmp_path / "a.py"
    src.write_text("def f():\n    pass\n")

    def crash(*_args):
        raise KeyError("grammar bug")

    monkeypatch.setattr(get_parser(), "_parser_for", crash)
    with pytest.raises(ParseError, match="grammar bug"):
        get_parser().parse_file(str(src))
    assert AnalysisWorker()._parse_one(str(src)) is None  # "keep previous functions"


@pytest.mark.parametrize(
    ("imports", "decorator"),
    [
        ("from typing import overload", "overload"),
        ("import typing", "typing.overload"),
        ("import typing as t", "t.overload"),
        ("from typing import overload as ov", "ov"),
        ("from typing_extensions import overload", "overload"),
        ("from typing import *", "overload"),
    ],
)
def test_python_overload_stubs_are_not_units(imports: str, decorator: str) -> None:
    stub = f"    @{decorator}\n    def invoke(self, x): ...\n"
    src = f"{imports}\nclass C:\n{stub}{stub}    def invoke(self, x):\n        return go(x)\n"
    (fn,) = get_parser().parse_file("m.py", source=src)
    assert fn.calls == ["go"] and fn.id == function_id("m.py", "C.invoke")


def test_python_own_overload_decorator_is_kept() -> None:
    src = "from .registry import overload\n@overload\ndef f():\n    g()\n"
    assert [f.calls for f in get_parser().parse_file("m.py", source=src)] == [["g"]]


# inline, not under fixtures/: the golden snapshot reads every source file there
_RUST_MACROS = """\
fn asserts() {
    assert_eq!(mk(), mk::<u8>());
    let v = vec![Foo::<u8>::new()];
    debug_assert!(crate::m::f() < 2);
}

fn methods(&self) {
    println!("{} {}", self.items.len(), x.get(key(1))?.unwrap());
    write!(out, "{}", s.parse::<Vec<u8>>(), u32::from(a));
    assert!(matches!(g(), _) && format!("{}", h()).is_empty);
}

fn inert() {
    let a = cfg!(all(unix, not(windows)));
    let b = stringify!(f(x));
    macro_call!(if (x) { fn helper(y: u8) {} });
}
"""


def test_rust_calls_inside_macro_arguments() -> None:
    fns = get_parser().parse_file("m.rs", source=_RUST_MACROS)
    found = {f.function_name: {(n, r) for n, r in f.call_refs} for f in fns}
    assert found["asserts"] == {("mk", ""), ("new", "Foo.<u8>"), ("f", "crate.m")}
    assert found["methods"] == {
        ("len", "self.items"),
        ("get", "x"),
        ("unwrap", "x.get(key(1))?"),
        ("key", ""),
        ("parse", "s"),
        ("from", "u32"),
        ("g", ""),
        ("h", ""),
    }
    assert found["inert"] == set()


_JS_CALLBACKS = """\
describe('list', () => {
  seed()
  beforeEach(() => reset())
  it('renders empty state', async () => {
    render()
    const rows = items.map((x) => row(x))
    await waitFor(() => check(rows))
  })
  it.each([[1, 2]])('adds %s', (a, b) => add(a, b))
  it.skip(`skipped one`, function () {
    later()
  })
})
test.describe.skip
test.only('playwright', async ({ page }) => {
  await test.step('go', async () => visit(page))
})
test.afterEach(async () => cleanup())
"""


@pytest.mark.parametrize(
    "name", ["a.test.ts", "a.spec.js", "a.test.mjs", "a.spec.cjs", "a.test.mts", "a.spec.cts"]
)
def test_js_test_callbacks_are_units(name: str) -> None:
    fns = get_parser().parse_file(name, source=_JS_CALLBACKS)
    assert [(f.function_name, f.calls) for f in fns] == [
        ("describe: list", ["seed"]),
        ("hook: beforeEach", ["reset"]),
        ("test: renders empty state", ["render", "map", "row", "waitFor", "check"]),
        ("test: adds %s", ["add"]),
        ("test: skipped one", ["later"]),
        ("test: playwright", ["step", "visit"]),
        ("hook: afterEach", ["cleanup"]),
    ]


def test_js_test_units_only_in_test_files_and_count_as_tests() -> None:
    from axiom.cli import is_test_path
    from axiom.services.gnn_service import get_gnn
    from axiom.services.insights import test_impact

    src = "import {add} from './m'\nit('adds', () => { const r = [1].map(x => add(x)) })\n"
    lib = "export function add(x) { return x }\n"
    parser = get_parser()
    assert parser.parse_file("src/plain.ts", source="it('x', () => f())\n") == []
    fns = parser.parse_file("m.ts", source=lib) + parser.parse_file("m.test.ts", source=src)
    graph = get_gnn().build_graph(fns, is_test=is_test_path)
    res = test_impact(graph, fns, {fns[0].id}, is_test=is_test_path)
    assert [t["name"] for t in res["tests"]] == ["test: adds"] and not res["run_all"]


def test_js_registration_calls_are_not_edges_but_same_named_project_calls_are() -> None:
    src = (
        "import {describe} from './d'\n"
        "describe.skip('s', () => {\n  it('a', () => expect(describe('x')).toBe(test(1)))\n"
        "  it.todo('later')\n  it.each(rows)('b', () => {})\n  beforeEach(setup)\n})\n"
    )
    fns = get_parser().parse_file("m.test.ts", source=src)
    assert [(f.function_name, f.calls) for f in fns] == [
        ("describe: s", []),
        ("test: a", ["toBe", "expect", "describe", "test"]),
        ("test: b", []),
    ]


@pytest.mark.parametrize("ext", ["mjs", "cjs", "mts", "cts"])
def test_module_suffix_test_files_count_as_tests(ext: str) -> None:
    from axiom.cli import is_test_path
    from axiom.services.insights import _is_test_file

    for name in (f"src/a.test.{ext}", f"src/a.spec.{ext}"):
        assert is_test_path(name) and _is_test_file(name)
    assert not is_test_path(f"src/a.{ext}") and not _is_test_file(f"src/a.{ext}")
    assert detect_language(f"a.{ext}") is not None


def test_js_titles_and_routes_stay_on_the_box() -> None:
    from axiom.services.embed_service import Embedder

    src = (
        "describe('admin password is hunter2', () => {\n"
        "  it('login v1.2 sk-live-abc', (done = 'x, hunter2') => {\n"
        "    function helper() { return go() }\n  })\n"
        "  beforeEach(() => reset())\n})\n"
        "app.get('/hunter2/secret', (req, res) => send(res))\n"
    )
    fns = get_parser().parse_file("a.test.js", source=src)
    out = {f.function_name: Embedder.build_descriptor(f) for f in fns}
    assert not any(w in d for d in out.values() for w in ("hunter2", "sk-live", "secret", "v1"))
    assert "function: describe.test.helper\n" in out["helper"]
    assert "function: describe.hook\n" in out["hook: beforeEach"]
    assert "function: GET\n" in out["GET /hunter2/secret"]


def test_js_hook_units_are_not_called_by_their_name() -> None:
    from axiom.services.gnn_service import get_gnn

    p = get_parser()
    fns = p.parse_file("setupTests.ts", source="export function init() { beforeEach(() => x()) }\n")
    fns += p.parse_file("a.test.ts", source="beforeEach(() => reset())\n")
    assert [f.function_name for f in fns][-1] == "hook: beforeEach"
    assert not get_gnn().build_graph(fns).call_edges()


@pytest.mark.parametrize("ext", ["js", "mjs", "cjs", "mts", "cts"])
def test_import_suffix_is_not_part_of_the_module(ext: str) -> None:
    src = f"import {{a}} from './lib/x.{ext}'\nfunction f() {{ a() }}\n"
    assert get_parser().parse_file("m.ts", source=src)[0].imports == {"a": ".lib.x.a"}


def test_js_mocha_spellings_and_commented_title() -> None:
    src = (
        "suite('s', () => {\n  context('c', () => {\n    specify('a', () => one())\n"
        "    xit('b', () => two())\n    fit(/* why */ 'd', () => three())\n  })\n"
        "  xit('pending')\n  xdescribe('e', () => {})\n})\n"
    )
    fns = get_parser().parse_file("a.spec.js", source=src)
    assert [(f.function_name, f.calls) for f in fns] == [
        ("describe: s", []),
        ("describe: c", []),
        ("test: a", ["one"]),
        ("test: b", ["two"]),
        ("test: d", ["three"]),
        ("describe: e", []),
    ]


def _rust_refs(body: str) -> list[list[str]]:
    return get_parser().parse_file("a.rs", source=f"fn a() {{\n{body}\n}}\n")[0].call_refs


def test_rust_macro_attributes_quotes_and_fn_traits_are_not_calls() -> None:
    body = (
        "bitflags! { #[derive(Debug)] struct F: u32 {} }\n"
        "m!(#![allow(unused)] #[cfg(test)] #name(1) #(#x),*);\n"
        "quote! { fn f() { exit(1) } };\nquote::quote_spanned!(s=> g());\n"
        "m!(impl Fn(u32), Box<dyn FnMut()>, T: FnOnce());"
    )
    assert _rust_refs(body) == []


@pytest.mark.parametrize(
    "expr",
    [
        '::std::env::var("X")',
        "<T as Tr>::make(1)",
        "<Vec<u8> as Tr>::make(1)",
        "::make(1)",
        "Self::new(1)",
        "Vec::<Vec<u8>>::with_capacity(3)",
        "a.b(1)[0].c(2)?.d(3)",
        "x.iter().collect::<Vec<_>>().len()",
        "(a).b()",
        "a < ::lim()",
    ],
)
def test_rust_macro_receivers_match_ordinary_code(expr: str) -> None:
    ordinary = _rust_refs(f"let _ = {expr};")
    macro = _rust_refs(f"dbg!(1, {expr});")
    assert sorted(macro) == sorted(ordinary) and ordinary


def test_python_later_local_def_shadows_typing_overload() -> None:
    head = "from typing import overload\n"
    local = "def overload(fn): return fn\n"
    use = "@overload\ndef f():\n    g()\n"

    def names(src: str) -> list[str]:
        return [f.function_name for f in get_parser().parse_file("m.py", source=src)]

    assert names(head + local + use) == ["overload", "f"]
    assert names(local + head + use + "def f(): pass\n") == ["overload", "f"]
    assert names("from typing import *\n" + local + use) == ["overload", "f"]
    fallback = "try:\n    from typing import overload\nexcept ImportError:\n"
    fallback += "    def overload(f): return f\n"
    assert names(fallback + use + "def f(): pass\n") == ["overload", "f"]


@pytest.mark.parametrize(
    "src",
    [
        'const o = {"some secret": () => go()}',
        "const o = {['some secret']: function () { go() }}",
        "const o = {[`some secret`]: () => go()}",
        'const o = {"some secret"() { go() }}',
        "class C { ['some secret']() { go() } }",
        'class C { "some secret" = () => go() }',
        'const o = {"some secret": useCallback(() => go())}',
    ],
)
def test_string_keys_name_units_but_stay_on_the_box(src: str) -> None:
    from axiom.services.embed_service import Embedder

    (fn,) = get_parser().parse_file("m.ts", source=src)
    assert "secret" in fn.function_name  # the local name is unchanged
    for unit in (fn, ParsedFunction.from_dict(fn.to_dict())):
        descriptor = Embedder.build_descriptor(unit)
        assert "secret" not in descriptor and "method\n" in descriptor


def test_units_nested_under_a_string_key_do_not_carry_it() -> None:
    from axiom.services.embed_service import Embedder

    src = 'const o = {"some secret": () => { function helper() { go() } }}\n'
    fns = {f.function_name: f for f in get_parser().parse_file("m.js", source=src)}
    assert "function: method.helper\n" in Embedder.build_descriptor(fns["helper"])
    plain = get_parser().parse_file("m.js", source="const o = {run: () => go()}")[0]
    assert not plain.public_name and "function: run\n" in Embedder.build_descriptor(plain)


def test_js_mocha_tdd_hooks_only_directly_inside_a_suite() -> None:
    src = (
        "suite('s', () => {\n  setup(() => a())\n  suiteTeardown(function () { b() })\n"
        "  test('t', () => { setup(() => c()); teardown() })\n})\n"
        "describe('d', () => { setup(() => d()) })\nsetup(() => e())\n"
    )
    fns = get_parser().parse_file("a.test.js", source=src)
    assert [(f.function_name, f.calls) for f in fns] == [
        ("describe: s", []),
        ("hook: setup", ["a"]),
        ("hook: suiteTeardown", ["b"]),
        ("test: t", ["setup", "c", "teardown"]),
        ("describe: d", ["setup", "d"]),
    ]


def test_vector_metadata_carries_no_source_text_names() -> None:
    from axiom.services.vector_store import _scalar_meta

    src = 'it("secret title", () => go())\nconst o = {"secret key": () => go()}\n'
    fns = get_parser().parse_file("a.test.js", source=src)
    metas = [_scalar_meta(f.to_dict(), "p") for f in fns]
    assert "secret" not in str(metas)
    assert [(m["function_name"], m["qualified_name"]) for m in metas] == [
        ("test", "test"),
        ("method", "method"),
    ]
    plain = get_parser().parse_file("a.py", source="class A:\n    def run(self): pass\n")[0]
    assert _scalar_meta(plain.to_dict(), "p")["qualified_name"] == "A.run"
