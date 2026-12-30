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
    assert fns["plain"].imports["fu"] == "api.users.fetchUser"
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


class _NoGrammar(ASTParser):
    def _parser_for(self, grammar):
        return None


def test_regex_fallback_accuracy():
    p = _NoGrammar()
    js = (
        "function a() {\n"
        + "  b();\n" * 40
        + "}\nfunction c(x) {\n  if (x) { return 1 }\n  else if (x) { return 2 }\n}\n"
    )
    fns = {f.function_name: f for f in p.parse_file("m.js", js)}
    assert set(fns) == {"a", "c"}  # `else if (` is not a function
    assert fns["a"].end_line == 42 and fns["a"].source_text.count("b();") == 40  # no truncation
    py = {
        f.function_name for f in p.parse_file("m.py", "def f():\n    g()\n\ndef g():\n    pass\n")
    }
    assert py == {"f", "g"}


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
