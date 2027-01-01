# Unit tests for axiom.services.insights (dead code, imports, cycles, hotspots, clones, impact).
from __future__ import annotations

import random
import re
from collections import defaultdict
from pathlib import Path

from axiom.cli import is_test_path
from axiom.facts.build import build_store
from axiom.facts.model import Fact
from axiom.services import insights as ins
from axiom.services.ast_service import ParsedFunction, collect_source_files, get_parser
from axiom.services.gnn_service import GraphEdge, GraphNode, IntentGraph, get_gnn
from tests.conftest import write_files

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "insights"


def build(root: Path) -> tuple[IntentGraph, list[ParsedFunction]]:
    fns: list[ParsedFunction] = []
    for f in collect_source_files(str(root)):
        fns += get_parser().parse_file(f)
    return get_gnn().build_graph(fns), fns


def conf_of(dead: list[dict], name: str) -> str | None:
    hits = [d["confidence"] for d in dead if d["name"] == name]
    return hits[0] if hits else None


# ── dead code ──────────────────────────────────────────────
def test_entry_points_not_reported_dead():
    root = FIX / "dead"
    g, fns = build(root)
    dead = ins.dead_code(g, fns, root=str(root))
    reported = {d["name"] for d in dead}
    for name in (
        "list_items", "add_item", "cli_cmd", "db", "on_start", "job",  # decorated entry points
        "__repr__", "main", "exported",  # dunder, main, export
    ):  # fmt: skip
        assert name not in reported, name
    assert conf_of(dead, "run") == "medium"  # override pair nobody calls: never high
    for name in ("cb_a", "cb_b"):  # callbacks passed as values: never high/medium
        assert conf_of(dead, name) in (None, "low"), name
    assert "localHelper" not in reported
    assert conf_of(dead, "_used_helper") == "medium"  # only its dead caller mentions it


def test_unreachable_and_unmentioned_is_high():
    root = FIX / "dead"
    g, fns = build(root)
    dead = ins.dead_code(g, fns, root=str(root))
    assert conf_of(dead, "_private_unused") == "high"
    assert conf_of(dead, "orphanLocal") == "high"  # file-local JS helper
    assert conf_of(dead, "public_unused_thing") == "high"  # an application: no importers
    hit = next(d for d in dead if d["name"] == "_private_unused")
    assert hit["file_path"] == "base.py" and hit["line"] > 0 and hit["reason"]


def test_go_exports_are_roots_and_tests_skipped(tmp_path):
    write_files(
        tmp_path,
        {
            "m.go": "package m\n\nfunc Exported() int {\n\treturn 1\n}\n\nfunc hidden() int {\n\treturn 2\n}\n",
            "tests/test_x.py": "def test_a():\n    return 1\n\n\ndef helper():\n    return 2\n",
        },
    )
    g, fns = build(tmp_path)
    dead = ins.dead_code(g, fns, root=str(tmp_path))
    assert conf_of(dead, "Exported") is None
    assert conf_of(dead, "hidden") == "high"
    assert conf_of(dead, "test_a") is None and conf_of(dead, "helper") is None


def test_dead_files(tmp_path):
    write_files(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/used.py": "def live():\n    return 1\n",
            "pkg/orphan.py": "def _a():\n    return 1\n\n\ndef _b():\n    return 2\n",
            "app.py": "from pkg.used import live\n\n\ndef main():\n    return live()\n",
        },
    )
    g, fns = build(tmp_path)
    dead = ins.dead_code(g, fns, root=str(tmp_path))
    df = ins.dead_files(g, fns, dead, root=str(tmp_path))
    assert [d["file_path"] for d in df] == ["pkg/orphan.py"]
    assert df[0]["functions"] == 2


def test_empty_inputs_never_raise():
    g = IntentGraph()
    assert ins.dead_code(g, []) == []
    assert ins.cycles(g) == [] and ins.cycles(g, level="function") == []
    assert ins.hotspots(g) == [] and ins.articulation_points(g) == []
    assert ins.clones([]) == []
    assert ins.modules(g)["nodes"] == []
    assert ins.test_impact(g, [], {"x"}, is_test=is_test_path)["run_all"] is True
    s = ins.summary(g, [])
    assert s["dead"]["total"] == 0 and s["top_hotspot"] is None
    odd = ParsedFunction("i", "", "python", "f", 0, 0, "")
    g.nodes["i"] = GraphNode("i", "f", "python", "")
    g.edges.append(GraphEdge("i", "ghost", "CALLS"))  # dangling edge
    assert ins.summary(g, [odd])["cycles"] == 0


# ── unused imports ─────────────────────────────────────────
def unused(code: str, path: str = "m.py") -> list[str]:
    return [d["name"] for d in ins.unused_imports(code, "python", path)]


def test_unused_imports_basic_and_aliases():
    code = "import os\nimport sys as s\nimport a.b.c\nfrom x import y, z\nprint(z, a)\n"
    assert unused(code) == ["os", "s", "y"]
    assert ins.unused_imports(code, "go", "m.go") == []
    assert ins.unused_imports("def (:", "python", "m.py") == []


def test_unused_imports_respects_all_future_reexports_and_strings():
    assert unused('import os\n__all__ = ["os"]\n') == []
    assert unused("from __future__ import annotations\n") == []
    assert unused("import os\n", "pkg/__init__.py") == []
    assert unused('from typing import Foo\n\ndef f(x: "Foo") -> None:\n    return None\n') == []
    assert unused("import os  # noqa: F401\n") == []
    assert unused("from x import *\n") == []


def test_unused_imports_type_checking():
    used = (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from m import T\n\n"
        'def f(x: "T") -> None:\n    return None\n'
    )
    assert unused(used) == []
    dead = "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from m import T\n"
    assert unused(dead) == ["T"]
    ann = "from m import T\n\ndef f(x: T) -> T:\n    return x\n"
    assert unused(ann) == []


# ── cycles ─────────────────────────────────────────────────
def acyclic(nodes: set[str], removed: set[tuple[str, str]], edges: list[tuple[str, str]]) -> bool:
    """Kahn's algorithm on `edges` restricted to `nodes`, minus `removed`."""
    keep = [(a, b) for a, b in edges if a in nodes and b in nodes and (a, b) not in removed]
    indeg = {n: 0 for n in nodes}
    out = defaultdict(list)
    for a, b in keep:
        indeg[b] += 1
        out[a].append(b)
    queue = [n for n, d in indeg.items() if d == 0]
    seen = 0
    while queue:
        v = queue.pop()
        seen += 1
        for w in out[v]:
            indeg[w] -= 1
            if indeg[w] == 0:
                queue.append(w)
    return seen == len(nodes)


def test_three_file_cycle_suggests_weakest_link():
    g, fns = build(FIX / "cycle3")
    cyc = ins.cycles(g, level="file")
    assert len(cyc) == 1 and cyc[0]["size"] == 3 and cyc[0]["edges"] == 3
    path = cyc[0]["example_path"]
    assert path[0] == path[-1] and len(path) == 4
    (s,) = cyc[0]["break_suggestions"]
    assert s["source"].endswith("c.py") and s["target"].endswith("a.py")
    assert "a1" in s["hint"] and "c3" in s["hint"]  # names the concrete callee and caller


def random_graph(n: int, m: int, files: int, seed: int) -> IntentGraph:
    rnd = random.Random(seed)
    g = IntentGraph()
    for i in range(n):
        g.nodes[f"n{i}"] = GraphNode(f"n{i}", f"fn{i}", "python", f"f{i % files}.py")
    for _ in range(m):
        a, b = rnd.randrange(n), rnd.randrange(n)
        g.edges.append(GraphEdge(f"n{a}", f"n{b}", "CALLS", float(rnd.randint(1, 5))))
    return g


def test_break_suggestions_make_every_scc_acyclic_function_level():
    g = random_graph(80, 150, 10, seed=3)
    cyc = ins.cycles(g, level="function", limit=100)
    assert cyc
    edges = [(e.source, e.target) for e in g.edges if e.source != e.target]
    for c in cyc:
        removed = {(s["source"], s["target"]) for s in c["break_suggestions"]}
        assert removed and not acyclic(set(c["nodes"]), set(), edges)
        assert acyclic(set(c["nodes"]), removed, edges), c["size"]
        assert len(removed) < c["edges"]  # reduces, doesn't delete everything


def test_break_suggestions_make_every_scc_acyclic_file_level():
    g = random_graph(120, 300, 12, seed=5)
    cyc = ins.cycles(g, level="file")
    assert cyc
    fe = [
        (g.nodes[e.source].file_path, g.nodes[e.target].file_path)
        for e in g.edges
        if g.nodes[e.source].file_path != g.nodes[e.target].file_path
    ]
    for c in cyc:
        removed = {(s["source"], s["target"]) for s in c["break_suggestions"]}
        assert acyclic(set(c["nodes"]), removed, fe)


def test_cycles_ignore_recursion_and_sort_by_size():
    g = IntentGraph()
    for i in "abcde":
        g.nodes[i] = GraphNode(i, i, "python", f"{i}.py")
    for a, b in (("a", "a"), ("a", "b"), ("b", "a"), ("c", "d"), ("d", "e"), ("e", "c")):
        g.edges.append(GraphEdge(a, b, "CALLS"))
    sizes = [c["size"] for c in ins.cycles(g, level="function")]
    assert sizes == [3, 2]


# ── hotspots / articulation / modules ──────────────────────
def star_graph() -> IntentGraph:
    g = IntentGraph()
    for i in ("hub", "a", "b", "c", "bridge", "x", "y"):
        g.nodes[i] = GraphNode(i, i, "python", f"{i}.py", risk_score=0.1)
    for a, b in (
        ("a", "hub"),
        ("b", "hub"),
        ("c", "hub"),
        ("hub", "bridge"),
        ("bridge", "x"),
        ("x", "y"),
    ):
        g.edges.append(GraphEdge(a, b, "CALLS"))
    return g


def test_hotspots_rank_hub_first_and_are_deterministic():
    g = star_graph()
    top = ins.hotspots(g, top=3)
    hub = next(t for t in top if t["function_id"] == "hub")  # hub and bridge are the chokepoints
    assert hub["fan_in"] == 3 and hub["fan_out"] == 1
    assert {t["function_id"] for t in top} == {"hub"}  # bridge has fan_in 1: below the floor
    assert ins.hotspots(g, top=3) == top
    assert {"pagerank", "betweenness", "fan_in", "fan_out", "risk_score", "score"} <= hub.keys()


def test_betweenness_sampled_matches_exact_ordering_for_bridge():
    # a long chain: middle nodes carry the most shortest paths
    g = IntentGraph()
    n = 2100
    for i in range(n):
        g.nodes[f"n{i}"] = GraphNode(f"n{i}", f"n{i}", "python", "f.py")
    for i in range(n - 1):
        g.edges.append(GraphEdge(f"n{i}", f"n{i + 1}", "CALLS"))
    for i in range(3, n):  # fan_in >= 3 everywhere; the chain still dominates betweenness
        g.edges += [GraphEdge(f"n{i - k}", f"n{i}", "CALLS") for k in (2, 3)]
    top = ins.hotspots(g, top=1)
    assert 300 < int(top[0]["function_id"][1:]) < 1800


def test_articulation_points():
    g = star_graph()
    ap = {a["name"]: a["components_if_removed"] for a in ins.articulation_points(g)}
    assert ap == {"hub": 4, "bridge": 2, "x": 2}


def test_modules_instability():
    g = IntentGraph()
    for i, f in (("a", "pkg/a.py"), ("b", "pkg/b.py"), ("c", "other/c.py")):
        g.nodes[i] = GraphNode(i, i, "python", f, risk_score=0.5)
    g.edges += [
        GraphEdge("a", "b", "CALLS", 2.0),
        GraphEdge("a", "c", "CALLS"),
        GraphEdge("b", "c", "CALLS"),
    ]
    m = ins.modules(g)
    by = {n["file"]: n for n in m["nodes"]}
    assert by["pkg/a.py"]["instability"] == 1.0 and by["pkg/a.py"]["ce"] == 2
    assert by["other/c.py"]["instability"] == 0.0 and by["other/c.py"]["ca"] == 2
    assert {"source": "pkg/a.py", "target": "pkg/b.py", "weight": 2.0} in m["edges"]
    pk = {n["file"]: n for n in m["packages"]["nodes"]}
    assert pk["pkg"]["ce"] == 1 and pk["pkg"]["fan_out"] == 2
    assert all(e["source"] != e["target"] for e in m["packages"]["edges"])


# ── clones ─────────────────────────────────────────────────
def test_clones_exact_near_and_unrelated():
    root = FIX / "clones"
    _, fns = build(root)
    groups = ins.clones(fns)
    by_kind = {g["kind"]: g for g in groups}
    exact = {m["name"] for m in by_kind["exact"]["members"]}
    assert exact == {"compute_totals", "calc"}  # renamed variables
    near = {m["name"] for m in by_kind["near"]["members"]}
    assert "compute_totals_v2" in near and near & exact
    assert 0.85 <= by_kind["near"]["similarity"] < 1.0
    assert all("load_config" not in {m["name"] for m in g["members"]} for g in groups)
    assert len(groups) == 2


def test_clones_respect_min_size():
    fn = ParsedFunction("i", "a.py", "python", "f", 1, 3, "def f():\n    return 1\n")
    fn2 = ParsedFunction("j", "b.py", "python", "f", 1, 3, "def f():\n    return 1\n")
    assert ins.clones([fn, fn2]) == []


def test_clones_skip_single_call_wrappers():
    """Route wrappers whose whole body calls one shared helper are not extractable clones."""
    src = (
        "async def {n}(top: int = Query(20, ge=1, le=500), project: Project = Depends(owned)):\n"
        '    """Doc."""\n    root = project.root_path\n'
        "    return await _cached(project, '{n}', (top,), lambda g, f: show(g, top, root))\n"
    )
    fns = [ParsedFunction(n, f"{n}.py", "python", n, 1, 6, src.format(n=n)) for n in ("hot", "art")]
    assert ins.clones(fns, min_lines=3, min_tokens=10) == []
    body = src.replace("    return await", "    x = top * 2\n    return await")
    fns = [ParsedFunction(n, f"{n}.py", "python", n, 1, 7, body.format(n=n)) for n in ("a", "b")]
    assert len(ins.clones(fns, min_lines=3, min_tokens=10)) == 1  # real logic still counts


def test_clones_other_language_tokens():
    body = (
        "function f(a) {\n"
        + "".join(f"  if (a > {i}) {{ a = a + {i}; }}\n" for i in range(12))
        + "}\n"
    )
    a = ParsedFunction("i", "a.js", "javascript", "f", 1, 14, body)
    b = ParsedFunction(
        "j", "b.js", "javascript", "g", 1, 14, re.sub(r"\ba\b", "zed", body).replace("f(", "q(")
    )
    (g,) = ins.clones([a, b])
    assert g["kind"] == "exact"


# ── test impact ────────────────────────────────────────────
def impact_project(tmp_path: Path):
    write_files(
        tmp_path,
        {
            "src/core.py": "def calc():\n    return 1\n\n\ndef lonely():\n    return 2\n",
            "src/util.py": "from core import calc\n\n\ndef wrapper():\n    return calc()\n",
            "tests/test_core.py": (
                "from util import wrapper\nfrom core import calc\n\n\n"
                "def test_plain():\n    assert wrapper()\n\n\n"
                "class TestCalc:\n    def test_it(self):\n        assert calc()\n"
            ),
            "web/lib.js": "export function fmt() { return 1; }\n",
            "web/lib.test.js": "import { fmt } from './lib';\nfunction t() { return fmt(); }\n",
            "solo/alone.py": "def only():\n    return 1\n",
        },
    )
    g, fns = build(tmp_path)
    rel = {f.id: f for f in fns}
    for f in fns:
        f.file_path = str(Path(f.file_path).relative_to(tmp_path))
    for n in g.nodes.values():
        n.file_path = str(Path(n.file_path).relative_to(tmp_path))
    return g, fns, rel


def ids(fns: list[ParsedFunction], name: str) -> str:
    return next(f.id for f in fns if f.function_name == name)


def test_impact_pytest_node_ids_including_class_methods(tmp_path):
    g, fns, _ = impact_project(tmp_path)
    r = ins.test_impact(g, fns, {ids(fns, "calc")}, is_test=is_test_path)
    nodes = sorted(t["node_id"] for t in r["tests"])
    assert nodes == ["tests/test_core.py::TestCalc::test_it", "tests/test_core.py::test_plain"]
    assert r["unmapped"] == [] and r["run_all"] is False


def test_impact_transitive_and_js_paths(tmp_path):
    g, fns, _ = impact_project(tmp_path)
    r = ins.test_impact(g, fns, {ids(fns, "wrapper")}, is_test=is_test_path)
    assert [t["node_id"] for t in r["tests"]] == ["tests/test_core.py::test_plain"]
    js = ins.test_impact(g, fns, {ids(fns, "fmt")}, is_test=is_test_path)
    assert [t["node_id"] for t in js["tests"]] == ["web/lib.test.js"]


def test_impact_unmapped_and_run_all(tmp_path):
    g, fns, _ = impact_project(tmp_path)
    # `lonely` has no tests; a tested sibling in its file must not hide that
    both = {ids(fns, "calc"), ids(fns, "lonely")}
    r = ins.test_impact(g, fns, both, is_test=is_test_path)
    assert r["unmapped"] == [ids(fns, "lonely")] and r["run_all"] is True
    # file with no tests at all -> run_all
    r2 = ins.test_impact(g, fns, {ids(fns, "only")}, is_test=is_test_path)
    assert r2["tests"] == [] and r2["run_all"] is True
    # unknown id -> conservative
    assert ins.test_impact(g, fns, {"nope"}, is_test=is_test_path)["run_all"] is True


def test_impact_changed_test_function_maps_to_itself(tmp_path):
    g, fns, _ = impact_project(tmp_path)
    r = ins.test_impact(g, fns, {ids(fns, "test_plain")}, is_test=is_test_path)
    assert [t["name"] for t in r["tests"]] == ["test_plain"] and not r["unmapped"]


def test_impact_go_and_java_node_ids():
    go = ParsedFunction("g", "p/x_test.go", "go", "TestA", 1, 3, "func TestA(t *testing.T) {}")
    jv = ParsedFunction(
        "j", "p/FooTest.java", "java", "check", 1, 3, "void check() {}", class_name="FooTest"
    )
    tgt = ParsedFunction("t", "p/x.go", "go", "A", 1, 2, "func A() {}")
    g = IntentGraph()
    for f in (go, jv, tgt):
        g.nodes[f.id] = GraphNode(f.id, f.function_name, f.language, f.file_path)
    g.edges += [GraphEdge("g", "t", "CALLS"), GraphEdge("j", "t", "CALLS")]
    r = ins.test_impact(g, [go, jv, tgt], {"t"}, is_test=is_test_path)
    assert sorted(t["node_id"] for t in r["tests"]) == ["FooTest#check", "p/x_test.go:TestA"]


# ── summary on a real fixture ──────────────────────────────
def test_summary_shape_on_fixture():
    root = FIX / "dead"
    g, fns = build(root)
    s = ins.summary(g, fns, root=str(root))
    assert s["dead"]["high"] >= 2 and s["dead"]["total"] == sum(
        s["dead"][k] for k in ("high", "medium", "low")
    )
    assert s["unused_imports"] >= 1 and s["modules"]["count"] >= 2
    assert set(s) >= {"dead_files", "cycles", "largest_cycle", "clones", "top_hotspot"}


def test_dynamic_prefix_and_external_base_are_low(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "m.py": (
                "import textwrap\nimport vendor\n\n"
                "class W(vendor.Wrapper):\n    def wrap_it(self):\n        return 1\n\n"
                "class T(textwrap.TextWrapper):\n"
                "    def own(self):\n        return 1\n\n"
                "    def fill(self, text):\n        return 1\n\n"
                "class D:\n    def _get_current_year(self):\n        return 1\n\n"
                "    def go(self, k):\n        return getattr(self, '_get_current_%s' % k)()\n"
            )
        },
    )
    g, fns = build(tmp_path)
    dead = ins.dead_code(g, fns, root=str(tmp_path))
    assert conf_of(dead, "_get_current_year") == "low"
    assert conf_of(dead, "wrap_it") == "low"
    assert conf_of(dead, "fill") == "low"  # TextWrapper calls it
    assert conf_of(dead, "own") == "medium"  # TextWrapper has no such method to call


def test_cycles_ignore_edges_into_tests_and_suggest_on_path() -> None:
    g = IntentGraph()
    for i, f in (("a", "a.py"), ("b", "b.py"), ("t", "tests/test_x.py")):
        g.nodes[i] = GraphNode(i, i, "python", f)
    g.edges += [
        GraphEdge("a", "b", "CALLS"),
        GraphEdge("b", "a", "CALLS"),
        GraphEdge("b", "t", "CALLS"),
        GraphEdge("t", "a", "CALLS"),
    ]
    (c,) = ins.cycles(g)
    assert c["size"] == 2
    path = c["example_path"]
    assert all(
        (s["source"], s["target"]) in set(zip(path, path[1:], strict=False))
        for s in c["break_suggestions"][:1]
    )


def test_nested_function_is_not_its_own_clone() -> None:
    body = "\n".join(f"    x{i} = foo({i}) + bar({i}) * baz({i})" for i in range(12))
    inner = "\n".join("    " + ln for ln in body.split("\n"))
    src = f"def outer():\n{body}\n    def inner():\n{inner}\n    return inner\n"
    from axiom.services.ast_service import get_parser

    fns = get_parser().parse_file("n.py", source=src)
    assert not ins.clones(fns, min_lines=3, min_tokens=10)


def test_inline_express_handlers_are_entry_points(tmp_path):
    """Inline `app.get('/x', (req, res) => ..)` handlers are parsed as routes, never dead code."""
    write_files(
        tmp_path,
        {
            "app.js": "const app = require('express')();\n"
            "app.get('/users/:id', (req, res) => {\n  res.send('<h1>' + req.params.id + '</h1>');\n});\n"
            "router.post(`/login`, auth, function (req, res) { res.end('ok'); });\n"
            "cache.get('k', () => 1);\n"
            "$.get('/api', function (data, status) { show(data); });\n",
        },
    )
    g, fns = build(tmp_path)
    names = {f.function_name: f for f in fns}
    assert {"GET /users/:id", "POST /login"} <= set(names)
    assert "GET k" not in names and "GET /api" not in names  # cache / HTTP-client callbacks
    assert names["GET /users/:id"].decorators == ["@app.get"]
    dead = {d["name"] for d in ins.dead_code(g, fns, root=str(tmp_path))}
    assert not dead & {"GET /users/:id", "POST /login"}
    xss = [n for n in g.nodes.values() if n.label == "GET /users/:id"]
    assert xss and "xss" in xss[0].features["signals"]


def test_modules_count_import_only_dependencies(tmp_path):
    """Coupling includes imports with no resolved call (constants, classes, re-exports)."""
    write_files(
        tmp_path,
        {
            "app/views.py": "from app.models import User\nfrom .utils import fmt\n\n"
            "def show():\n    return fmt\n",
            "app/models.py": "class User:\n    def name(self):\n        return 'u'\n",
            "app/utils.py": "def fmt():\n    return 1\n",
            "lib/utils.py": "def fmt():\n    return 2\n",  # same suffix: must not be picked
            "web/main.js": "import { get } from './api/users';\nfunction run() { return 1 }\n",
            "web/api/users.js": "export function get() { return 2 }\n",
        },
    )
    g, fns = build(tmp_path)
    edges = {
        (e["source"], e["target"])
        for e in ins.modules(g, root=str(tmp_path), functions=fns)["edges"]
    }
    assert ("app/views.py", "app/models.py") in edges
    assert ("app/views.py", "app/utils.py") in edges
    assert ("app/views.py", "lib/utils.py") not in edges
    assert ("web/main.js", "web/api/users.js") in edges
    assert not {(e["source"], e["target"]) for e in ins.modules(g, root=str(tmp_path))["edges"]}


def test_module_lambdas_link_only_locally_or_by_import(tmp_path):
    """Regression: `log = lambda m: ..` must not gain callers that merely use the name `log`."""
    write_files(
        tmp_path,
        {
            "a.py": "import os\nlog = lambda m: os.system(m)\n",
            "b.py": "def run(log):\n    log('x')\n",
            "c.py": "from a import log\n\ndef go():\n    log('x')\n",
        },
    )
    g, fns = build(tmp_path)
    label = {n.id: (n.label, n.file_path.rsplit("/", 1)[-1]) for n in g.nodes.values()}
    calls = {(label[e.source], label[e.target]) for e in g.edges}
    assert (("go", "c.py"), ("log", "a.py")) in calls
    assert (("run", "b.py"), ("log", "a.py")) not in calls


def test_js_property_and_object_key_callbacks_are_not_dead(tmp_path):
    """ws.onopen = () => .. and { provideHover: .. } are invoked by the runtime, not by our code."""
    write_files(
        tmp_path,
        {
            "sock.js": "function connect(ws) {\n  ws.onopen = () => {\n    ws.send('hi');\n  };\n"
            "  ws.onmessage = (m) => {\n    console.log(m);\n  };\n}\nexport { connect };\n",
            "hover.ts": "export function register(vscode: any) {\n"
            "  vscode.languages.registerHoverProvider('*', { provideHover: (d: any) => {\n"
            "    return d;\n  } });\n}\n",
            "unused.js": "function neverCalled() {\n  return 1;\n}\n",
        },
    )
    g, fns = build(tmp_path)
    dead = {
        d["name"] for d in ins.dead_code(g, fns, root=str(tmp_path)) if d["confidence"] != "low"
    }
    assert not dead & {"onopen", "onmessage", "provideHover"}
    assert "neverCalled" in dead


def test_uncalled_overloaded_function_is_judged_like_any_other(tmp_path):
    stub = "@overload\ndef _pick(x: int) -> int: ...\n"
    write_files(
        tmp_path,
        {"m.py": f"from typing import overload\n{stub}{stub}def _pick(x):\n    return x\n"},
    )
    g, fns = build(tmp_path)
    assert conf_of(ins.dead_code(g, fns, root=str(tmp_path)), "_pick") == "high"
    assert ParsedFunction.from_dict(fns[0].to_dict()).stub_words == 2


def test_dead_cycle_is_dead_and_entry_chain_is_live(tmp_path):
    """Regression: "someone calls it" is not life; only a path from an entry point is."""
    write_files(
        tmp_path,
        {
            "m.py": "def _a():\n    return _b()\n\ndef _b():\n    return _a()\n\n"
            "def _lone():\n    return _only_from_lone()\n\ndef _only_from_lone():\n    return 1\n\n"
            "def _step():\n    return 2\n\ndef _boot():\n    return _step()\n\n_boot()\n",
        },
    )
    g, fns = build(tmp_path)
    dead = ins.dead_code(g, fns, root=str(tmp_path))
    assert {d["name"]: d["confidence"] for d in dead} == {
        "_a": "medium",
        "_b": "medium",
        "_lone": "high",
        "_only_from_lone": "medium",
    }


def test_exports_entry_points_and_runtime_traces_are_roots(tmp_path):
    write_files(
        tmp_path,
        {
            "pkg/__init__.py": "from pkg.api import shown\n",
            "pkg/api.py": "__all__ = ['listed']\n\ndef shown():\n    return 1\n\n"
            "def listed():\n    return 2\n\ndef script():\n    return 3\n\n"
            "def traced():\n    return 4\n",
            "pyproject.toml": '[project.scripts]\nx = "pkg.api:script"\n',
        },
    )
    g, fns = build(tmp_path)
    traced = next(f.id for f in fns if f.function_name == "traced")
    assert {d["name"] for d in ins.dead_code(g, fns, root=str(tmp_path))} == {"traced"}
    g.nodes[traced].features["spawn_count"] = 2
    assert ins.dead_code(g, fns, root=str(tmp_path)) == []


def test_duck_typed_public_method_is_never_high(tmp_path):
    """Regression: an object handed to a library has its public methods called there."""
    write_files(
        tmp_path,
        {"m.py": "class Wrapper:\n    def read1(self, n):\n        return n\n"},
    )
    g, fns = build(tmp_path)
    assert conf_of(ins.dead_code(g, fns, root=str(tmp_path)), "read1") == "medium"


def test_produces_never_keeps_code_alive_but_a_live_reader_demotes(tmp_path):
    """A setter nobody calls stays flagged; a live reader of its field only lowers the band."""
    write_files(tmp_path, {"m.py": "def main():\n    pass\n\ndef _set_total():\n    pass\n"})
    g, fns = build(tmp_path)
    ids = {f.function_name: f.id for f in fns}
    assert conf_of(ins.dead_code(g, fns, root=str(tmp_path)), "_set_total") == "high"
    store = build_store(fns, g)
    store.add(
        Fact(kind, ids[name], "field:total", "test", "1")
        for kind, name in (("consumes", "main"), ("produces", "_set_total"))
    )
    (hit,) = ins.dead_code(g, fns, root=str(tmp_path), store=store)
    assert hit["confidence"] == "medium"
    assert hit["reason"] == "field:total is read by main; another writer may exist"


def test_tests_left_unparsed_do_not_count_as_module_level_code(tmp_path):
    """`check` judges without the tests first; their bodies must not be scanned as import code."""
    write_files(
        tmp_path,
        {
            "m.py": "def _probe():\n    return 1\n",
            "tests/test_m.py": "from m import _probe\n\ndef test_it():\n    assert _probe()\n",
        },
    )
    g, fns = build(tmp_path)
    product = [f for f in fns if f.function_name == "_probe"]
    assert [d["name"] for d in ins.dead_code(g, product, root=str(tmp_path))] == ["_probe"]
    assert ins.dead_code(g, fns, root=str(tmp_path)) == []


def test_untyped_receivers_and_values_keep_every_candidate_alive(tmp_path):
    """Regression: 80 held-out false positives were methods called on receivers of unknown type."""
    write_files(
        tmp_path,
        {
            "m.py": "class A:\n    def flush_now(self):\n        pass\n\n    def size_now(self):\n"
            "        pass\n\nclass B:\n    def flush_now(self):\n        pass\n\n"
            "def _as_value():\n    pass\n\ndef main(stream):\n    stream.flush_now()\n"
            "    return stream.size_now, {'k': _as_value}\n",
        },
    )
    g, fns = build(tmp_path)
    assert ins.dead_code(g, fns, root=str(tmp_path)) == []


def test_only_code_mentions_give_life_other_mentions_lower_the_band(tmp_path):
    write_files(
        tmp_path,
        {
            "m.py": "def _in_string():\n    pass\n\ndef _in_template():\n    pass\n\n"
            "def _by_dead():\n    pass\n\ndef _dead():\n    _by_dead()\n\n"
            "class C:\n    def _member(self):\n        pass\n\n    def __getattr__(self, n):\n"
            "        return n\n\ndef main():\n    return '_in_string'  # _dead\n",
            "page.html": "{{ _in_template }}\n",
        },
    )
    g, fns = build(tmp_path)
    dead = ins.dead_code(g, fns, root=str(tmp_path))
    assert {d["name"]: d["confidence"] for d in dead} == {
        "_in_string": "low",
        "_in_template": "low",
        "_member": "medium",  # private: whoever looks it up spells it in a string
        "_by_dead": "medium",
        "_dead": "high",  # a comment calls nothing
    }


def test_library_public_api_is_a_root(tmp_path):
    """Regression: a library's public names have callers the project cannot show."""
    files = {
        "pkg/__init__.py": "",
        "pkg/api.py": "def shown():\n    pass\n\nclass Box:\n    def open_it(self):\n"
        "        pass\n\ndef _hidden():\n    pass\n",
        "pkg/_impl.py": "def internal():\n    pass\n",
    }
    write_files(tmp_path, files)
    g, fns = build(tmp_path)
    assert not ins.is_library(str(tmp_path))
    assert len(ins.dead_code(g, fns, root=str(tmp_path))) == 4
    write_files(tmp_path, {"pyproject.toml": "[project]\nname = 'pkg'\n"})
    assert ins.is_library(str(tmp_path))
    dead = ins.dead_code(g, fns, root=str(tmp_path))
    assert {d["name"] for d in dead} == {"_hidden", "internal"}


def test_insights_never_pause_gc_themselves(tmp_path, monkeypatch):
    """The API runs them in a pool thread, and gc is process wide: only the CLI may pause it."""
    import gc

    from axiom.services import insights
    from axiom.services.ast_service import get_parser
    from axiom.services.gnn_service import get_gnn

    path = tmp_path / "a.py"
    path.write_text("def f():\n    return 1\n\n\ndef g():\n    return f()\n")
    functions = get_parser().parse_file(str(path), path.read_text())
    graph = get_gnn().build_graph(functions)
    paused = []
    monkeypatch.setattr(gc, "disable", lambda: paused.append(True))
    insights.summary(graph, functions, root=str(tmp_path))
    insights.dead_code(graph, functions, root=str(tmp_path))
    insights.test_impact(
        graph, functions, {functions[0].id}, is_test=lambda p: False, root=str(tmp_path)
    )
    assert not paused
