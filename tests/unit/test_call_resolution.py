"""Call-graph resolution: edge confidence, REF edges, typed receivers, scoping and monorepos."""

import gc
from pathlib import Path

import pytest

from axiom.cli import load_project, main
from axiom.services import gnn_service, insights, scan_cache
from axiom.services.gnn_service import IntentGraph, Use, get_gnn
from axiom.services.module_paths import file_segs as _file_segs
from axiom.services.predict_service import get_predictor


def build(root: Path, files: dict[str, str]) -> IntentGraph:
    """Graph of `files` written under `root`."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    return load_project(root)[1]


def links(graph: IntentGraph, root: Path) -> dict[tuple[str, str], tuple[str, str]]:
    """{("file:Qual.name", ...): (type, confidence)} for every call/reference edge."""

    def name(i: str) -> str:
        n = graph.nodes[i]
        cls = f"{n.label}@{n.start_line}"
        return f"{Path(n.file_path).relative_to(root).as_posix()}:{cls}"

    return {
        (name(e.source), name(e.target)): (e.type, e.confidence) for e in graph.call_edges(Use.VIEW)
    }


def pairs(graph: IntentGraph) -> set[tuple[str, str, str]]:
    """(caller label, callee label, edge type)."""
    return {
        (graph.nodes[e.source].label, graph.nodes[e.target].label, e.type)
        for e in graph.call_edges(Use.VIEW)
    }


def test_monorepo_import_links_the_nearest_module(tmp_path):
    g = build(
        tmp_path,
        {
            "svc1/app/main.py": "from app.utils import helper\n\ndef run():\n    helper()\n",
            "svc1/app/utils.py": "def helper():\n    return 1\n",
            "svc2/app/utils.py": "def helper():\n    return 2\n",
        },
    )
    assert links(g, tmp_path) == {
        ("svc1/app/main.py:run@3", "svc1/app/utils.py:helper@1"): ("CALLS", "import")
    }


@pytest.mark.parametrize("module", ["mod", "index"])
def test_python_file_named_mod_or_index_is_a_module(tmp_path, module):
    g = build(
        tmp_path,
        {
            f"pkg/{module}.py": "def helper():\n    return 1\n",
            "main.py": f"from pkg.{module} import helper\n\ndef run():\n    helper()\n",
        },
    )
    assert pairs(g) == {("run", "helper", "CALLS")}


def test_package_files_collapse_only_in_their_language():
    assert _file_segs("a/mod.rs")[0] == ["a"]
    assert _file_segs("a/index.ts")[0] == ["a"]
    assert _file_segs("a/__init__.py")[0] == ["a"]
    assert _file_segs("a/mod.py")[0] == ["a", "mod"]


@pytest.mark.parametrize(
    "caller",
    ["def notes_from(show):\n    show()\n", "def notes_from(x):\n    show = x\n    show()\n"],
)
def test_parameter_or_local_does_not_link_to_a_foreign_nested_def(tmp_path, caller):
    nested = "def change():\n    def show():\n        return 1\n    return 2\n\n"
    g = build(tmp_path, {"a.py": nested + caller})
    assert not [p for p in pairs(g) if p[0] == "notes_from"]


def test_nested_def_is_visible_from_its_enclosing_function_only(tmp_path):
    g = build(
        tmp_path,
        {
            "a.py": "class C:\n    def m(self):\n        def inner():\n            pass\n"
            "        inner()\n\ndef other():\n    inner()\n"
        },
    )
    assert pairs(g) == {("m", "inner", "CALLS")}


def test_js_callback_parameter_is_not_a_global_call(tmp_path):
    g = build(
        tmp_path,
        {
            "a.js": "export function next() { return 1 }\n",
            "b.js": "function handle(req, next) { next() }\n",
        },
    )
    assert pairs(g) == set()


def test_functions_passed_by_reference_get_ref_edges(tmp_path):
    g = build(
        tmp_path,
        {
            "w.py": "import threading\n\n"
            "def fa():\n    pass\n\ndef fb():\n    pass\n\ndef fc(x):\n    pass\n\n"
            "class State:\n"
            "    @classmethod\n    def from_dict(cls, d):\n        pass\n\n"
            "    def parse(self):\n        pass\n\n"
            "    def run(self, loop, pool):\n"
            "        loop.run_in_executor(None, State.from_dict, {})\n"
            "        pool.submit(self.parse)\n"
            "        threading.Thread(target=fa).start()\n"
            "        sorted([], key=fc)\n"
            "        return {'k': fb}\n"
        },
    )
    # what a library is known to run is a call of the function that hands it over
    run = {("run", t, "CALLS") for t in ("from_dict", "parse", "fa", "fc")}
    assert pairs(g) == run | {("run", "fb", "REF")}
    assert [r["function_name"] for r in get_predictor().predict_blast_radius(g, _id(g, "fa"))] == [
        "run"
    ]


def test_js_references(tmp_path):
    g = build(
        tmp_path,
        {
            "a.js": "function onClick() {}\nfunction twice(x) { return x }\n"
            "function setup(el, arr) {\n  el.addEventListener('x', onClick)\n  arr.map(twice)\n}\n"
        },
    )
    assert pairs(g) == {("setup", "onClick", "REF"), ("setup", "twice", "REF")}


def test_names_in_comments_strings_and_locals_are_not_references(tmp_path):
    g = build(
        tmp_path,
        {
            "a.py": "def target():\n    pass\n\n"
            "def run(sink):\n    # sink(target)\n    s = 'sink(target)'\n\n"
            "def other(target):\n    print(target)\n"
        },
    )
    assert pairs(g) == set()


def test_annotated_parameter_types_the_receiver(tmp_path):
    g = build(
        tmp_path,
        {
            "ctx.py": "class _Ctx:\n    def resolve(self):\n        pass\n\n"
            "class Other:\n    def resolve(self):\n        pass\n",
            "use.py": "from ctx import _Ctx\n\ndef f(ctx: _Ctx):\n    ctx.resolve()\n\n"
            "def g(ctx: '_Ctx | None' = None):\n    ctx.resolve()\n",
        },
    )
    assert links(g, tmp_path) == {
        ("use.py:f@3", "ctx.py:resolve@2"): ("CALLS", "import"),
        ("use.py:g@6", "ctx.py:resolve@2"): ("CALLS", "import"),
    }


def test_external_annotation_never_falls_back_to_a_guess(tmp_path):
    g = build(
        tmp_path,
        {
            "a.py": "class Repo:\n    def persist(self):\n        pass\n",
            "b.py": "from sqlalchemy import Session\n\ndef f(db: Session):\n    db.persist()\n",
        },
    )
    assert pairs(g) == set()


def test_typescript_annotation_and_constructed_receiver(tmp_path):
    g = build(
        tmp_path,
        {
            "store.ts": "export class Store { get() { return 1 } }\n"
            "export class Cache { get() { return 2 } }\n",
            "use.ts": "import { Store } from './store';\n"
            "function a(s: Store) { s.get() }\nfunction b() { new Store().get() }\n",
        },
    )
    got = links(g, tmp_path)
    assert got[("use.ts:a@2", "store.ts:get@1")] == ("CALLS", "import")
    assert {k for k in got if k[0].startswith("use.ts:b")} == {("use.ts:b@3", "store.ts:get@1")}


def test_self_never_links_to_a_same_named_class_in_another_file(tmp_path):
    g = build(
        tmp_path,
        {
            "a.py": "class Child:\n    def go(self):\n        self.helper()\n",
            "b.py": "class Child:\n    def helper(self):\n        pass\n",
        },
    )
    assert pairs(g) == set()


def test_constructor_calls_link_to_the_initialiser(tmp_path):
    g = build(
        tmp_path,
        {
            "m.py": "class Base:\n    def __init__(self):\n        pass\n\n"
            "class Sub(Base):\n    def run(self):\n        pass\n",
            "use.py": "import m\nfrom m import Base as B\n\ndef a():\n    B()\n\n"
            "def b():\n    m.Sub()\n\ndef c(B):\n    B()\n",
            "w.js": "class W { constructor() {} }\nfunction make() { return new W() }\n",
        },
    )
    assert {(s, t) for s, t, _ in pairs(g)} == {
        ("a", "__init__"),
        ("b", "__init__"),
        ("make", "constructor"),
    }


def _id(graph: IntentGraph, label: str) -> str:
    return next(i for i, n in graph.nodes.items() if n.label == label)


GUESSY = {
    "a.py": "from b import pong\n\ndef ping(thing):\n    pong()\n\n"
    "def _lonely():\n    pass\n\ndef user(obj):\n    obj.frobnicate()\n",
    "b.py": "class K:\n    def frobnicate(self):\n        pass\n\n"
    "def pong(x=None):\n    x.ping_back()\n",
    "c.py": "from a import user\n\nclass L:\n    def ping_back(self):\n        user(1)\n",
}


def test_guessed_edges_are_stored_but_excluded_by_default(tmp_path):
    g = build(tmp_path, GUESSY)
    guessed = {(s[5:], t[5:]) for (s, t), (_, c) in links(g, tmp_path).items() if c == "guess"}
    assert guessed == {("user@9", "frobnicate@2"), ("pong@5", "ping_back@4")}
    frob = _id(g, "frobnicate")
    predictor = get_predictor()
    assert predictor.predict_blast_radius(g, frob) == []
    found = predictor.predict_blast_radius(g, frob, include_guessed=True)
    assert "user" in {r["function_name"] for r in found}
    assert g.callers(frob) == []
    # a -> b (exact) -> c (guess) -> a (import) is a file cycle only when guesses count
    assert insights.cycles(g) == []
    assert len(insights.cycles(g, include_guessed=True)) == 1


def test_confidence_survives_snapshots_and_old_snapshots_still_load(tmp_path):
    g = build(tmp_path, GUESSY)
    data = g.to_dict()
    again = IntentGraph.from_dict(data)
    assert [(e.confidence, e.type) for e in again.edges] == [
        (e.confidence, e.type) for e in g.edges
    ]
    for edge in data["edges"]:
        del edge["confidence"]
    data["edges"][0]["weight"], data["edges"][1]["weight"] = 0.5, 1.0
    assert [e.confidence for e in IntentGraph.from_dict(data).edges[:2]] == ["guess", "exact"]


def test_cli_include_guessed_flag(tmp_path, capsys):
    build(tmp_path, GUESSY)
    args = ["insights", str(tmp_path), "--only", "cycles"]
    assert main(args) == 0
    plain = capsys.readouterr().out
    assert main([*args, "--include-guessed"]) == 0
    assert capsys.readouterr().out != plain


def confident(graph: IntentGraph) -> set[tuple[str, str]]:
    """(caller label, "file:line" of the callee) for edges shown by default."""
    return {
        (graph.nodes[e.source].label, f"{Path(n.file_path).parent.name}/{n.label}@{n.start_line}")
        for e in graph.call_edges(include_guessed=False)
        for n in [graph.nodes[e.target]]
    }


@pytest.mark.parametrize(
    "files",
    [
        {
            "a.js": "function run() { return 1 }\n"
            "function cfg() { return { run: 1, other: 2 } }\n"
        },
        {
            "a.ts": "export function run(): number { return 1 }\n"
            "export function cfg(): void { const o: { run: number } = null; log(o) }\n"
        },
        {
            "a.py": "def handler():\n    pass\n\ndef reg(cb):\n    pass\n\n"
            "def outer():\n    def inner(handler):\n        return reg(handler)\n"
            "    return 1\n"
        },
    ],
    ids=["js-key", "ts-type-key", "nested-parameter"],
)
def test_no_reference_from_keys_or_shadowed_names(tmp_path, files):
    g = build(tmp_path, files)
    assert not {p for p in pairs(g) if p[2] == "REF" and p[1] in ("run", "handler")}


BASES = {
    "pkg/a/base.py": "class Base:\n    def save(self):\n        return 1\n",
    "pkg/b/base.py": "class Base:\n    def save(self):\n        return 2\n",
}


@pytest.mark.parametrize("body", ["super().save()", "self.save()"])
def test_base_class_resolves_through_the_import(tmp_path, body):
    child = "from pkg.a.base import Base\n\nclass Child(Base):\n    def go(self):\n        "
    g = build(tmp_path, {**BASES, "pkg/b/child.py": f"{child}return {body}\n"})
    assert confident(g) == {("go", "a/save@2")}


def test_base_chosen_by_distance_alone_is_a_guess(tmp_path):
    child = "class Child(Base):\n    def go(self):\n        return super().save()\n"
    g = build(
        tmp_path,
        {
            **BASES,
            "pkg/b/child.py": f"from pkg import Base\n\n{child}",
            "pkg/__init__.py": "def setup():\n    pass\n",
        },
    )
    assert not confident(g)
    assert [e.confidence for e in g.call_edges()] == ["guess"]


FOOBAR = (
    "class Foo:\n    def run(self):\n        pass\n\n"
    "class Bar:\n    def run(self):\n        pass\n\n"
    "def mk(x=None):\n    pass\n\n"
)


@pytest.mark.parametrize(
    "body",
    [
        "class C:\n    def go(self, x):\n        self.x = Foo()\n        x.run()\n",
        "def go(x):\n    mk(x=Foo())\n    x.run()\n",
        "def go(x: Foo):\n    x = load()\n    x.run()\n",
    ],
    ids=["attribute", "keyword", "annotated-then-reassigned"],
)
def test_no_receiver_type_from_unrelated_or_conflicting_bindings(tmp_path, body):
    g = build(tmp_path, {"a.py": FOOBAR + body})
    found = {e.confidence for e in g.call_edges() if g.nodes[e.target].label.endswith("run")}
    # an annotated parameter usually keeps its type when reassigned: possible, never certain
    assert found == ({"may"} if "x: Foo" in body else set())


def test_java_method_of_an_unrelated_class_is_a_guess(tmp_path):
    g = build(
        tmp_path,
        {
            "A.java": "class A {\n  void go() {\n    helper();\n  }\n}\n",
            "B.java": "class B {\n  void helper() {\n    int x = 1;\n  }\n}\n",
        },
    )
    assert [e.confidence for e in g.call_edges()] == ["guess"]


def test_external_import_does_not_match_a_project_path_suffix(tmp_path):
    g = build(
        tmp_path,
        {
            "myapp/utils/text.py": "def slugify(s):\n    return s\n",
            "web/views.py": "from django.utils.text import slugify\n\n"
            "def view(x):\n    return slugify(x)\n",
        },
    )
    assert not pairs(g)


def test_function_local_import_shadows_a_local_def(tmp_path):
    g = build(
        tmp_path,
        {"a.py": "def json():\n    pass\n\ndef go():\n    import json\n    return json()\n"},
    )
    assert not pairs(g)


def test_dead_code_counts_guessed_callers(tmp_path):
    build(
        tmp_path,
        {
            "svc.py": "class Pay:\n    def process_payment_now(self):\n        pass\n",
            "api.py": "def handle(svc):\n    svc.process_payment_now()\n",
        },
    )
    fns, g = load_project(tmp_path)
    dead = {d["name"]: d["confidence"] for d in insights.dead_code(g, fns)}
    assert dead.get("process_payment_now") != "high"


MRO = {
    "second-base": (
        "class A:\n    def f(self):\n        pass\n\nclass B(A):\n    pass\n\n"
        "class X:\n    def f(self):\n        pass\n\n"
        "class C(B, X):\n    def g(self):\n        CALL\n",
        2,
    ),
    "diamond": (
        "class A:\n    def f(self):\n        pass\n\nclass B(A):\n    def h(self):\n        pass\n\n"
        "class B2(A):\n    def f(self):\n        pass\n\n"
        "class C(B, B2):\n    def g(self):\n        CALL\n",
        10,
    ),
}


@pytest.mark.parametrize("call", ["self.f()", "super().f()"])
@pytest.mark.parametrize("case", MRO)
def test_inheritance_follows_c3_method_resolution_order(tmp_path, case, call):
    source, line = MRO[case]
    g = build(tmp_path, {"a.py": source.replace("CALL", call)})
    assert [g.nodes[e.target].start_line for e in g.call_edges()] == [line]


def test_c3_order_across_files(tmp_path):
    files = {
        "a.py": "class A:\n    def f(self):\n        pass\n",
        "b.py": "from a import A\n\nclass B(A):\n    def h(self):\n        pass\n",
        "x.py": "class X:\n    def f(self):\n        pass\n",
        "c.py": "from b import B\nfrom x import X\n\nclass C(B, X):\n"
        "    def g(self):\n        self.f()\n",
    }
    g = build(tmp_path, files)
    assert [Path(g.nodes[e.target].file_path).name for e in g.call_edges()] == ["a.py"]


def test_unresolved_base_keeps_an_inherited_method_from_being_exact(tmp_path):
    g = build(
        tmp_path,
        {
            "a.py": "from lib import Mixin\n\nclass X:\n    def f(self):\n        pass\n\n"
            "class C(Mixin, X):\n    def g(self):\n        self.f()\n"
        },
    )
    assert [e.confidence for e in g.call_edges()] == ["import"]


@pytest.mark.parametrize(
    "files,target",
    [
        (
            {
                "pkg/b.py": "def f():\n    pass\n",
                "pkg/sub/b.py": "def f():\n    pass\n",
                "pkg/sub/a.py": "from ..b import f\n\ndef run():\n    f()\n",
            },
            "pkg/b.py",
        ),
        (
            {
                "pkg/__init__.py": "def f():\n    pass\n",
                "pkg/sub/__init__.py": "def f():\n    pass\n",
                "pkg/sub/a.py": "from .. import f\n\ndef run():\n    f()\n",
            },
            "pkg/__init__.py",
        ),
        (
            {
                "src/util.js": "export function f() {}\n",
                "src/app/util.js": "export function f() {}\n",
                "src/app/a.js": "import { f } from '../util';\nfunction run() { f() }\n",
            },
            "src/util.js",
        ),
        (
            {
                "tsconfig.json": '{\n  // alias\n  "compilerOptions": '
                '{"baseUrl": ".", "paths": {"@/*": ["./src/*"],}}\n}\n',
                "src/lib/util.ts": "export function f() {}\n",
                "other/lib/util.ts": "export function f() {}\n",
                "src/a.ts": "import { f } from '@/lib/util';\nfunction run() { f() }\n",
            },
            "src/lib/util.ts",
        ),
        (
            {
                "go.mod": "module github.com/acme/tool\n",
                "internal/util/util.go": "package util\n\nfunc F() {}\n",
                "vendor/x/internal/util/util.go": "package util\n\nfunc F() {}\n",
                "cmd/main.go": 'package main\n\nimport "github.com/acme/tool/internal/util"\n\n'
                "func run() { util.F() }\n",
            },
            "internal/util/util.go",
        ),
        (
            {
                "Cargo.toml": "[package]\nname = 'x'\n",
                "src/net.rs": "pub fn f() {}\n",
                "src/other/net.rs": "pub fn f() {}\n",
                "src/other/a.rs": "use crate::net::f;\nfn run() { f(); }\n",
            },
            "src/net.rs",
        ),
        (
            {
                "Cargo.toml": "[package]\nname = 'x'\n",
                "src/net.rs": "pub fn f() {}\n",
                "src/other/net.rs": "pub fn f() {}\n",
                "src/other/a.rs": "use super::net::f;\nfn run() { f(); }\n",
            },
            "src/other/net.rs",
        ),
    ],
    ids=["py-parent", "py-package", "js-relative", "ts-alias", "go-mod", "rs-crate", "rs-super"],
)
def test_imports_are_anchored_to_the_importing_file(tmp_path, files, target):
    g = build(tmp_path, files)
    got = [
        Path(g.nodes[e.target].file_path).relative_to(tmp_path).as_posix() for e in g.call_edges()
    ]
    assert got == [target]


@pytest.mark.parametrize(
    "files",
    [
        {
            "lib/express.js": "export function f() {}\n",
            "a.js": "import { f } from 'express';\nfunction run() { f() }\n",
        },
        {
            "go.mod": "module github.com/acme/tool\n",
            "x/errors/e.go": "package errors\n\nfunc F() {}\n",
            "main.go": 'package main\n\nimport "x/errors"\n\nfunc run() { errors.F() }\n',
        },
    ],
    ids=["js-package", "go-third-party"],
)
def test_external_specifiers_link_to_nothing(tmp_path, files):
    assert not pairs(build(tmp_path, files))


@pytest.mark.parametrize(
    "use", ["import pkg\n{f}pkg.get()\n", "from pkg import get\n{f}get()\n"], ids=["attr", "from"]
)
def test_a_module_attribute_is_never_a_method(tmp_path, use):
    """`pkg.get` is the module function, however many classes of the package define `get`."""
    g = build(
        tmp_path,
        {
            "pkg/__init__.py": "from pkg.api import get\n",
            "pkg/api.py": "def get():\n    pass\n",
            "pkg/models.py": "class A:\n    def get(self):\n        pass\n"
            "    def only(self):\n        pass\n",
            "main.py": use.format(f="def run():\n    ")
            + "def other():\n    import pkg\n    pkg.only()\n",
        },
    )
    got = [
        (g.nodes[e.source].label, Path(g.nodes[e.target].file_path).name, e.confidence)
        for e in g.call_edges()
    ]
    assert got == [("run", "api.py", "import")]


def _edge_set(graph: IntentGraph) -> list[tuple[str, str, str, float, str]]:
    return sorted((e.source, e.target, e.type, e.weight, e.confidence) for e in graph.edges)


# Real repos when the benchmark has cloned them (scripts/eval_callgraph.py), fixtures always.
_EVAL_ROOTS = [
    Path(__file__).parents[1] / "fixtures",
    *sorted(p for p in (Path(__file__).parents[2] / ".axiom" / "corpus").glob("*") if p.is_dir()),
]


@pytest.mark.parametrize("root", _EVAL_ROOTS, ids=lambda p: p.name)
def test_skipping_scope_parses_never_changes_an_edge(root, monkeypatch):
    """The textual pre-check before typing a receiver gives the edges typing it always would."""
    functions, graph = load_project(root)
    monkeypatch.setattr(gnn_service._Resolver, "could_supply", lambda *_: True)
    assert _edge_set(graph) == _edge_set(get_gnn().build_graph(functions))


@pytest.mark.parametrize(
    "typed",
    [
        "x = Foo()",
        "x: Foo = make()",
        'x: typing.Optional["Foo"] = None',
        "x: None | Foo = make()",
        "x: Optional[\n        Foo\n    ] = None",
        "x = pkg.Foo()",
    ],
)
def test_the_pre_check_sees_every_spelling_of_a_type(tmp_path, typed):
    g = build(
        tmp_path,
        {
            "pkg.py": "class Foo:\n    def get(self):\n        pass\n",
            "other.py": "class Bar:\n    def get(self):\n        pass\n",
            "main.py": f"import pkg\nfrom pkg import Foo\n\ndef run():\n    {typed}\n    x.get()\n",
        },
    )
    assert [Path(g.nodes[e.target].file_path).name for e in g.call_edges()] == ["pkg.py"]


def test_a_rest_parameter_shadows_a_module_function(tmp_path):
    src = "function handler() {}\nfunction f(...handler) { handler() }\n"
    assert not build(tmp_path, {"a.js": src}).call_edges()


@pytest.mark.parametrize(
    ("use", "can_bind"),
    [
        ("Foo.objects()", False),
        ("Foo[0]", False),
        ("x = Foo\n", True),
        ("import Foo.bar", True),
        ("def f(*Foo):", True),
        ("[...Foo]", True),
    ],
)
def test_only_a_bindable_spelling_parses_a_scope(use, can_bind):
    assert gnn_service._written_bare(use, "Foo") is can_bind


@pytest.mark.parametrize("enabled", [True, False])
def test_the_cli_pauses_gc_and_restores_it(tmp_path, monkeypatch, enabled):
    seen: list[bool] = []
    scan, resolve = scan_cache._compute, gnn_service._Resolver.resolve

    def spy(real):
        def run(*a):
            seen.append(gc.isenabled())
            if len(seen) > 2:
                raise RuntimeError("boom")
            return real(*a)

        return run

    monkeypatch.setattr(scan_cache, "_compute", spy(scan))
    monkeypatch.setattr(gnn_service._Resolver, "resolve", spy(resolve))
    was = gc.isenabled()
    (gc.enable if enabled else gc.disable)()
    try:
        build(tmp_path, {"a.py": "def f():\n    pass\n"})
        assert gc.isenabled() is enabled
        with pytest.raises(RuntimeError):
            build(tmp_path, {"b.py": "def f():\n    pass\n"})
        assert gc.isenabled() is enabled
    finally:
        (gc.enable if was else gc.disable)()
    assert seen == [False, False, False]


@pytest.mark.parametrize(
    "annotation", ["Svc[]", "readonly Svc[]", "Svc[][]", "Array<Svc>", "Svc[] | null", "Svc<T>[]"]
)
def test_a_typescript_array_is_not_its_element(tmp_path, annotation):
    src = f"class Svc {{ filter() {{}} }}\nfunction go(s: {annotation}) {{ s.filter() }}\n"
    assert all(e.confidence == "guess" for e in build(tmp_path, {"a.ts": src}).call_edges())


@pytest.mark.parametrize(
    ("name", "src"),
    [
        ("a.ts", "class Svc<T> { run() {} }\nfunction go(s: Svc<string[]>) { s.run() }\n"),
        ("a.py", "class Svc:\n    def run(self): pass\ndef go(s: Svc[int]):\n    s.run()\n"),
    ],
)
def test_a_generic_class_is_still_the_class(tmp_path, name, src):
    assert [e.confidence for e in build(tmp_path, {name: src}).call_edges()] == ["exact"]


def test_a_walrus_binding_types_its_name(tmp_path):
    src = (
        "class Svc:\n    def run(self): pass\nclass Other:\n    def run(self): pass\n"
        "def go():\n    if s := Svc():\n        s.run()\n"
    )
    g = build(tmp_path, {"a.py": src})
    assert [g.nodes[e.target].start_line for e in g.call_edges()] == [2]


def test_a_class_extending_the_same_named_class_of_a_package_inherits_from_it(tmp_path):
    g = build(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/testing.py": "class Case:\n    def fetch(self):\n        return 1\n",
            "pkg/util.py": "import pkg.testing\n\n\nclass Case(pkg.testing.Case):\n    pass\n\n\ndef unused():\n    pass\n",
            "use.py": "from pkg.util import Case\n\n\nclass Mine(Case):\n"
            "    def go(self):\n        self.fetch()\n",
        },
    )
    assert ("go", "fetch", "CALLS") in pairs(g)
