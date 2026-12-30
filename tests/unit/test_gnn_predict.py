"""Risk signals, call resolution and graph round-trip tests (PRD §7.4)."""

from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from axiom.services.ast_service import ParsedFunction, function_id, get_parser
from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph, get_gnn

FIX = Path(__file__).resolve().parent.parent / "fixtures"


def fn(name, src="return 1", calls=(), file="f.py", lang="python", cls="", refs=None, imports=None):
    q = f"{cls}.{name}" if cls else name
    return ParsedFunction(
        id=function_id(file, q, 0), file_path=file, language=lang, function_name=name,
        start_line=1, end_line=10, source_text=src, calls=list(calls), qualified_name=q,
        class_name=cls, call_refs=refs or [[c, ""] for c in calls], imports=imports or {},
    )  # fmt: skip


def edges(graph):
    return {(graph.nodes[e.source].label, graph.nodes[e.target].label) for e in graph.edges}


def signals(src, lang="python"):
    g = get_gnn().build_graph(
        [fn("f", src, lang=lang, file=f"f.{ {'python': 'py', 'javascript': 'js'}[lang] }")]
    )
    return next(iter(g.nodes.values()))


def test_false_positive_names_not_flagged():
    for src in (
        "filesystem = 1",
        "tokenizer = load()",
        "format_date(x)",
        "x = reformat(y)",
        "executor.run()",
        "def evaluate(): pass",
    ):
        assert signals(src).features["signals"] == [], src


def test_real_signals_flagged():
    assert "eval_call" in signals("eval(user)").features["signals"]
    assert "shell_true" in signals("subprocess.run(cmd, shell=True)").features["signals"]
    assert "pickle_load" in signals("pickle.loads(b)").features["signals"]
    assert "yaml_unsafe_load" in signals("yaml.load(f)").features["signals"]
    assert (
        "yaml_unsafe_load"
        not in signals("yaml.load(f, Loader=yaml.SafeLoader)").features["signals"]
    )
    assert "os_system" in signals("os.system(c)").features["signals"]
    assert "weak_hash" in signals("hashlib.md5(x)").features["signals"]
    assert "hardcoded_secret" in signals("api_key = 'abcdef123456'").features["signals"]
    assert (
        "sql_format" in signals('cur.execute(f"SELECT * FROM t WHERE id={i}")').features["signals"]
    )
    assert "js_inner_html" in signals("el.innerHTML = x", "javascript").features["signals"]


def test_risky_scores_above_benign():
    g = get_gnn().build_graph([fn("bad", "eval(x)\nos.system(y)"), fn("ok", "return filesystem")])
    s = {n.label: n.risk_score for n in g.nodes.values()}
    assert s["bad"] > s["ok"] and all(0 <= v <= 1 for v in s.values())


def test_same_file_preferred_and_no_cross_language():
    a = fn("go", calls=["util"], file="a.py")
    same = fn("util", file="a.py")
    other = fn("util", file="b.py")
    js = fn("util", file="c.js", lang="javascript")
    g = get_gnn().build_graph([a, same, other, js])
    assert [(e.source, e.target) for e in g.edges] == [(a.id, same.id)]
    g2 = get_gnn().build_graph([a, js])
    assert g2.edges == []


def test_self_calls_use_same_class_and_no_self_loops():
    run = fn("run", cls="A", refs=[["step", "self"], ["run", ""]])
    sa = fn("step", cls="A")
    sb = fn("step", cls="B")
    g = get_gnn().build_graph([run, sa, sb])
    assert [(e.source, e.target) for e in g.edges] == [(run.id, sa.id)]
    assert run.called_by == [] and sa.called_by == [run.id]


def test_import_resolution_and_ambiguity_weight():
    caller = fn("c", refs=[["helper", "uh"]], imports={"uh": "utils.helpers"}, file="app/main.py")
    right = fn("helper", file="utils/helpers.py")
    wrong = fn("helper", file="other/stuff.py")
    g = get_gnn().build_graph([caller, right, wrong])
    assert [(e.source, e.target) for e in g.edges] == [(caller.id, right.id)]
    # ambiguity weighting is exercised on JS: a bare Python call with no import never links
    amb = fn("c2", calls=["dupe"], file="m.js", lang="javascript")
    d1, d2 = fn("dupe", file="x.js", lang="javascript"), fn("dupe", file="y.js", lang="javascript")
    g = get_gnn().build_graph([amb, d1, d2])
    assert sorted(e.weight for e in g.edges) == [0.5, 0.5]
    many = [fn("dupe", file=f"z{i}.py") for i in range(6)]
    assert get_gnn().build_graph([amb, *many]).edges == []


def test_external_module_call_not_linked():
    c = fn("c", refs=[["loads", "json"]], imports={"json": "json"})
    local = fn("loads", file="mine.py")
    assert get_gnn().build_graph([c, local]).edges == []


def test_fixture_graph_end_to_end():
    fns = get_parser().parse_file(str(FIX / "sample.py"))
    g = get_gnn().build_graph(fns)
    assert ("Service.run" and "run", "top") in edges(g) and ("top", "helper") in edges(g)
    run = next(n for n in g.nodes.values() if n.label == "run")
    assert run.features["fan_out"] >= 2 and "fan_in" in run.features


def test_graph_roundtrip_and_helpers():
    a, b = fn("a", calls=["b"]), fn("b")
    g = get_gnn().build_graph([a, b])
    g2 = IntentGraph.from_dict(g.to_dict())
    assert g2.to_dict() == g.to_dict()
    assert g2.callers(b.id) == [a.id] and g2.callees(a.id) == [b.id]
    assert g2.neighbors(a.id) == [(b.id, 1.0)] and g2.neighbors("nope") == []
    g2.nodes["z"] = GraphNode("z", "z", "python", "z.py")
    g2.edges.append(GraphEdge("z", a.id, "CALLS"))
    assert g2.callers(a.id) == ["z"]  # index refreshed after mutation


def test_codebase_health_in_range():
    assert 0.0 <= get_gnn().codebase_health(get_gnn().build_graph([fn("a", "eval(x)")])) <= 1.0


@settings(max_examples=25, deadline=None)
@given(st.text(min_size=0, max_size=200))
def test_score_bounded_for_arbitrary_source(src):
    node = next(iter(get_gnn().build_graph([fn("f", src)]).nodes.values()))
    assert 0.0 <= node.risk_score <= 1.0


def test_unknown_receiver_does_not_link_common_method():
    c = fn("c", refs=[["get", "d"], ["helper", "d"]])
    get = fn("get", file="s.py", cls="Store")
    helper = fn("helper", file="s.py", cls="Store")
    g = get_gnn().build_graph([c, get, helper])
    assert edges(g) == {("c", "helper")}  # unique non-stoplist name: linked at 0.5
    assert [e.weight for e in g.edges] == [0.5]


def test_self_call_links_only_within_own_class_and_ctor_receiver():
    run = fn("run", cls="A", refs=[["helper", "self"]])
    other = fn("helper", cls="B", file="b.py")
    assert get_gnn().build_graph([run, other]).edges == []
    mk = fn("mk", src="x = Foo()\nx.bar()", refs=[["bar", "x"], ["bar", "y"]])
    foo, baz = fn("bar", cls="Foo", file="f.py"), fn("bar", cls="Baz", file="g.py")
    g = get_gnn().build_graph([mk, foo, baz])
    assert [(e.source, e.target) for e in g.edges] == [(mk.id, foo.id)]


def test_signals_ignore_comments_and_string_data_but_catch_real_code():
    for src in (
        'x = "eval(x)"',
        "# os.system(cmd)\nreturn 1",
        '"""docs: pickle.loads(b)"""\nreturn 1',
        "msg = f'call os.system() now'",
        "x = \"cur.execute(f'SELECT {a}')\"",
        "# token = 'abcdef123456'",
    ):
        assert signals(src).features["signals"] == [], src
    assert "eval_call" in signals("# note\nreturn eval(x)").features["signals"]
    assert "os_system" in signals('def f():\n    """d"""\n    os.system(c)').features["signals"]
    assert "hardcoded_secret" in signals("token = 'abcdef123456'").features["signals"]
    assert "eval_call" not in signals("// eval(x)\nreturn 1", "javascript").features["signals"]
    assert "eval_call" in signals("return eval(x)", "javascript").features["signals"]


def test_no_signal_hub_stays_low_and_breakdown_sums():
    hub = fn("make_user", "return 1")
    callers = [
        fn(f"c{i}", calls=["make_user"], file=f"c{i}.py", imports={"make_user": "f.make_user"})
        for i in range(50)
    ]
    bad = fn("bad", "def bad(x, y):\n    eval(x)\n    os.system(y)", file="b.py")
    g = get_gnn().build_graph([hub, *callers, bad])
    assert g.nodes[hub.id].features["fan_in"] == 50 and g.nodes[hub.id].risk_score < 0.35
    assert g.nodes[bad.id].risk_score >= 0.7
    for n in g.nodes.values():
        assert abs(sum(n.features["risk_breakdown"].values()) - n.risk_score) < 0.01


def test_builtin_method_name_unknown_receiver_does_not_link():
    c = fn("c", refs=[["count", "x"], ["unique_thing", "x"]])
    s = fn("count", file="s.py", cls="S")
    u = fn("unique_thing", file="u.py", cls="U")
    assert edges(get_gnn().build_graph([c, s, u])) == {("c", "unique_thing")}


def test_js_template_expressions_and_regex_literals_are_not_masked():
    sig = lambda src: signals(src, "javascript").features["signals"]  # noqa: E731
    assert "eval_call" in sig("return `x ${eval(x)}`")
    assert "eval_call" in sig("return `a ${`b ${eval(y)}`} c`")
    assert "eval_call" in sig("const r = /a\\/*b/;\neval(x)")
    assert "eval_call" in sig("const r = /[/*]/;\neval(x)")
    assert sig("return `just eval(x) text`") == []
    assert sig("// eval(x)\n/* eval(y) */ return 1") == []


def test_collect_source_files_drops_symlinks_outside_root(tmp_path):
    from axiom.services.ast_service import collect_source_files

    root, out = tmp_path / "proj", tmp_path / "outside"
    root.mkdir()
    out.mkdir()
    (root / "a.py").write_text("def a():\n    return 1\n")
    (out / "secret.py").write_text("def s():\n    return 2\n")
    (root / "link.py").symlink_to(out / "secret.py")
    (root / "dirlink").symlink_to(out, target_is_directory=True)
    assert [Path(f).name for f in collect_source_files(str(root))] == ["a.py"]


def test_unknown_receiver_is_only_ever_a_guess() -> None:
    from axiom.services.ast_service import ParsedFunction
    from axiom.services.gnn_service import _Resolver

    def mk(i: str, name: str, refs: list[list[str]]) -> ParsedFunction:
        return ParsedFunction(
            id=i, file_path=f"{name}.js", language="javascript", function_name=name,
            start_line=1, end_line=2, source_text="x", calls=[r[0] for r in refs], call_refs=refs,
        )  # fmt: skip

    fns = [mk("a", "handler", [["redirect", "res"]]), mk("b", "redirect", [])]
    assert [c for _, _, c in _Resolver(fns).resolve().values()] == ["guess"]
