# Function values followed from where they are made to where they are called.
"""Tests for the value-flow analysis and its library summaries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from axiom.api import graph as graph_api
from axiom.cli import load_project
from axiom.facts.providers import BUILTIN
from axiom.services import insights
from axiom.services.flow_models import CALLS, IDENTITY, PARTIAL, REGISTRARS
from axiom.services.gnn_service import Use, takes
from axiom.services.predict_service import get_predictor
from axiom.services.value_flow import CAP, live

DEFS = "def f(x=None):\n    pass\n\n\ndef g(x=None):\n    pass\n\n\n"


def calls(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    """(caller, callee) qualified names of every certain-enough CALLS edge."""
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    functions, graph = load_project(root)
    name = {fn.id: fn.qualified_name for fn in functions}
    return {
        (name[e.source], name[e.target])
        for e in graph.call_edges(Use.VIEW, include_guessed=False, refs=False)
    }


def one(root: Path, body: str) -> set[tuple[str, str]]:
    return calls(root, {"a.py": DEFS + body})


@pytest.mark.parametrize(
    "body",
    [
        "def apply(h):\n    h()\n\n\ndef go():\n    apply(f)\n",
        "def apply(*, cb):\n    cb()\n\n\ndef go():\n    apply(cb=f)\n",
        "def apply(h=f):\n    h()\n",
        "def make():\n    return f\n\n\ndef apply():\n    make()()\n",
        "def apply():\n    h = f\n    k = h\n    k()\n",
        "def apply():\n    table = {'a': f}\n    table['a']()\n",
        "def apply():\n    d = {}\n    d['a'] = f\n    d['a']()\n",
        "def apply():\n    todo = []\n    todo.append(f)\n    for h in todo:\n        h()\n",
        "def apply():\n    d = {'a': f}\n    d.get('a')()\n",
        "def wrap(*args, **kwargs):\n    inner(*args, **kwargs)\n\n\n"
        "def inner(h):\n    h()\n\n\ndef go():\n    wrap(f)\n",
        "import functools\n\n\ndef apply():\n    h = functools.partial(f, 1)\n    h()\n",
        "class S:\n    def __init__(self, cb):\n        self.cb = cb\n\n"
        "    def apply(self):\n        self.cb()\n\n\ndef go():\n    S(f)\n",
        "class S:\n    def apply(self):\n        self.cb()\n\n\n" "def go(s: S):\n    s.cb = f\n",
        "REG = None\n\n\ndef add():\n    global REG\n    REG = f\n\n\ndef apply():\n    REG()\n",
    ],
)
def test_a_function_value_reaches_the_call_that_runs_it(tmp_path: Path, body: str) -> None:
    assert {callee for _, callee in one(tmp_path, body)} & {"f"}
    assert "g" not in {callee for _, callee in one(tmp_path, body)}


def test_the_wrapper_of_a_decorator_calls_what_it_decorates(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "def deco(func):\n    def wrapper():\n        return func()\n\n    return wrapper\n\n\n"
        "@deco\ndef target():\n    pass\n",
    )
    assert ("deco.wrapper", "target") in found


def test_a_callable_instance_runs_its_call(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class C:\n    def __call__(self):\n        return 1\n\n\n"
        "def apply(h):\n    h()\n\n\ndef go():\n    apply(C())\n",
    )
    assert ("apply", "C.__call__") in found


def test_a_self_call_may_run_an_override(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class A:\n    def m(self):\n        return 1\n\n    def go(self):\n        self.m()\n\n\n"
        "class B(A):\n    def m(self):\n        return 2\n",
    )
    assert {("A.go", "A.m"), ("A.go", "B.m")} <= found


@pytest.mark.parametrize(
    "bind",
    ["x = A() if c else B()", "x = c or B()\n    x = A()", "x = A()\n    x = B()", "x = make(c)"],
)
def test_a_receiver_of_several_classes_links_each(tmp_path: Path, bind: str) -> None:
    src = (
        "class A:\n    def m(self):\n        pass\n\n\nclass B:\n    def m(self):\n        pass\n\n\n"
        "def make(c):\n    if c:\n        return A()\n    return B()\n\n\n"
        f"def go(c: A):\n    {bind}\n    x.m()\n"
    )
    assert {("go", "A.m"), ("go", "B.m")} <= calls(tmp_path, {"a.py": src})


def test_past_the_cap_a_site_says_nothing(tmp_path: Path) -> None:
    many = "".join(f"def h{k}():\n    pass\n\n\n" for k in range(CAP + 1))
    uses = "".join(f"    apply(h{k})\n" for k in range(CAP + 1))
    found = one(tmp_path, f"{many}def apply(h):\n    h()\n\n\ndef go():\n{uses}")
    assert not {c for s, c in found if s == "apply"}


HOF = {  # summary key -> (import, statement that hands `f` to it)
    "threading.Thread": ("import threading", "threading.Thread(target=f)"),
    "multiprocessing.Process": ("import multiprocessing", "multiprocessing.Process(target=f)"),
    "threading.Timer": ("import threading", "threading.Timer(1, f)"),
    ".submit": ("", "pool.submit(f, 1)"),
    ".map": ("", "pool.map(f, [1])"),
    "map": ("", "map(f, [1])"),
    "filter": ("", "filter(f, [1])"),
    "sorted": ("", "sorted([1], key=f)"),
    "min": ("", "min([1], key=f)"),
    "max": ("", "max([1], key=f)"),
    ".sort": ("", "[1].sort(key=f)"),
    "functools.reduce": ("from functools import reduce", "reduce(f, [1])"),
    "atexit.register": ("import atexit", "atexit.register(f)"),
    "signal.signal": ("import signal", "signal.signal(2, f)"),
    ".call_soon": ("", "loop.call_soon(f)"),
    ".call_soon_threadsafe": ("", "loop.call_soon_threadsafe(f)"),
    ".call_later": ("", "loop.call_later(1, f)"),
    ".call_at": ("", "loop.call_at(1, f)"),
    ".run_in_executor": ("", "loop.run_in_executor(None, f)"),
    ".add_done_callback": ("", "task.add_done_callback(f)"),
    "asyncio.to_thread": ("import asyncio", "asyncio.to_thread(f)"),
    "fastapi.Depends": ("from fastapi import Depends", "Depends(f)"),
    "django.urls.path": ("from django.urls import path", "path('a', f)"),
    "django.urls.re_path": ("from django.urls import re_path", "re_path('a', f)"),
}


def test_every_summary_has_a_case() -> None:
    assert set(HOF) == set(CALLS)


@pytest.mark.parametrize("key", sorted(HOF))
def test_a_library_summary_runs_what_it_is_handed(tmp_path: Path, key: str) -> None:
    imports, statement = HOF[key]
    found = one(tmp_path, f"{imports}\n\n\ndef go(pool, loop, task):\n    {statement}\n")
    assert ("go", "f") in found and ("go", "g") not in found


def test_a_project_function_is_not_taken_for_the_library_one(tmp_path: Path) -> None:
    found = one(tmp_path, "def submit(x):\n    pass\n\n\ndef go():\n    map = submit\n    map(f)\n")
    assert ("go", "f") not in found


WRAPPERS = sorted(IDENTITY - {"typing.cast"} | PARTIAL)


@pytest.mark.parametrize("key", WRAPPERS)
def test_a_wrapping_helper_keeps_the_function(tmp_path: Path, key: str) -> None:
    module, _, name = key.rpartition(".")
    imports = f"from {module} import {name}" if module else ""
    found = one(tmp_path, f"{imports}\n\n\ndef go():\n    h = {name}(f)\n    h()\n")
    assert ("go", "f") in found


def test_a_cached_run_solves_like_a_cold_one_through_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seeded edits of where values are made, passed and called."""
    import random

    from axiom.core.config import environment_settings

    monkeypatch.setenv("AXIOM_CACHE_DIR", str(tmp_path / "cache"))
    environment_settings.cache_clear()
    root = tmp_path / "p"
    root.mkdir()

    def edges(cached: bool) -> set[tuple[str, str, str, str]]:
        functions, graph = load_project(root, use_cache=cached)
        name = {fn.id: fn.qualified_name for fn in functions}
        return {(name[e.source], name[e.target], e.type, e.confidence) for e in graph.edges}

    rng = random.Random(7)
    leaves = ["f", "g", "k"]
    for _ in range(40):
        made, passed, extra = rng.choice(leaves), rng.choice(leaves), rng.choice(leaves)
        defined = [n for n in leaves if n != rng.choice(leaves) or rng.random() < 0.7]
        files = {
            "defs.py": "".join(f"def {n}():\n    pass\n\n\n" for n in defined),
            "make.py": f"from defs import *\n\n\ndef make():\n    return {made}\n",
            "use.py": "from defs import *\nfrom make import make\n\n\n"
            "def apply(h):\n    h()\n    make()()\n\n\n"
            f"def go():\n    apply({passed})\n"
            + (f"    apply({extra})\n" if rng.random() < 0.5 else "")
            + ("\n\ndef other():\n    pass\n" if rng.random() < 0.3 else ""),
        }
        for name, text in files.items():
            if rng.random() < 0.6 or not (root / name).exists():
                (root / name).write_text(text)
        assert edges(True) == edges(False)
        assert edges(True) == edges(False)  # and replayed unchanged
    environment_settings.cache_clear()


def test_decorating_is_a_call_of_the_enclosing_function_not_of_the_decorated(
    tmp_path: Path,
) -> None:
    found = one(
        tmp_path,
        "class App:\n    def hook(self, func):\n        return func\n\n\n"
        "def build(app: App):\n    @app.hook\n    def handler():\n        pass\n\n    return handler\n",
    )
    assert ("build", "App.hook") in found
    assert ("build.handler", "App.hook") not in found


def test_a_decorator_factory_does_not_make_the_caller_run_what_it_builds(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class Command:\n    def __call__(self):\n        return 1\n\n\n"
        "def command():\n    def deco(func) -> Command:\n        return Command()\n\n    return deco\n\n\n"
        "def build():\n    @command()\n    def cli():\n        pass\n\n    return cli\n",
    )
    assert ("build", "Command.__call__") not in found


def test_a_function_that_returns_its_argument_gives_each_caller_its_own(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "def same(h):\n    return h\n\n\ndef first():\n    same(f)()\n\n\n"
        "def second():\n    same(g)()\n",
    )
    assert ("first", "f") in found and ("second", "g") in found
    assert ("first", "g") not in found and ("second", "f") not in found


def test_a_property_value_is_not_the_property(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class C:\n    @property\n    def kind(self):\n        return 1\n\n"
        "    @kind.setter\n    def kind(self, value):\n        pass\n\n"
        "    def go(self):\n        self.kind()\n",
    )
    functions, graph = load_project(tmp_path)
    at = {f.id: (f.function_name, f.start_line) for f in functions}
    # naming it runs the getter; what that returns is called, never the setter
    sure = [
        at[e.target] for e in graph.edges if at[e.source][0] == "go" and e.confidence != "guess"
    ]
    assert ("C.go", "C.kind") in found and sure == [("kind", 11)]


def test_a_method_is_not_the_function_nested_in_it_under_the_same_name(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class C:\n    def wrap(self, h):\n        def wrap():\n            return h()\n\n"
        "        return wrap\n\n\ndef apply(h):\n    h(1)\n\n\ndef go(c: C):\n    apply(c.wrap)\n",
    )
    assert ("apply", "C.wrap") in found and ("apply", "C.wrap.wrap") not in found


def test_a_class_attribute_holds_what_the_class_body_names(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class Store:\n    def __init__(self):\n        self.data = 1\n\n\n"
        "class App:\n    store_class = Store\n\n    def go(self):\n        self.store_class()\n",
    )
    assert ("App.go", "Store.__init__") in found


def test_cls_may_build_a_subclass(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "class A:\n    def __init__(self):\n        self.a = 1\n\n    @classmethod\n"
        "    def make(cls):\n        return cls()\n\n\n"
        "class B(A):\n    def __init__(self):\n        self.b = 1\n",
    )
    assert {("A.make", "A.__init__"), ("A.make", "B.__init__")} <= found


def test_an_unbound_cls_is_not_the_class(tmp_path: Path) -> None:
    found = one(tmp_path, "class A:\n    def go(self):\n        return cls()\n")
    assert not {c for s, c in found if s == "A.go"}


def test_the_dashboard_sees_the_flow_tier(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(DEFS + "def apply(h):\n    h()\n\n\ndef go():\n    apply(f)\n")
    _, graph = load_project(tmp_path)
    assert "flow" in {e["confidence"] for e in graph.to_dict()["edges"]}


def test_wraps_returns_a_decorator_not_what_it_copies_from(tmp_path: Path) -> None:
    found = one(
        tmp_path,
        "import functools\n\n\ndef outer(func):\n    @functools.wraps(func)\n"
        "    def wrapper():\n        return func()\n\n    return wrapper\n\n\n"
        "def go():\n    outer(f)\n",
    )
    assert ("outer.wrapper", "f") in found
    assert ("outer", "f") not in found


def test_a_site_with_one_target_is_flow_and_with_several_is_may(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        DEFS + "def one_(h):\n    h()\n\n\ndef two(h):\n    h()\n\n\n"
        "def go():\n    one_(f)\n    two(f)\n    two(g)\n"
    )
    functions, graph = load_project(tmp_path)
    name = {fn.id: fn.qualified_name for fn in functions}
    got = {(name[e.source], name[e.target]): (e.confidence, e.weight) for e in graph.edges}
    assert got[("one_", "f")] == ("flow", 1.0)
    assert got[("two", "f")] == got[("two", "g")] == ("may", 0.5)


def refs(root: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    for name, text in files.items():
        (root / name).write_text(text)
    functions, graph = load_project(root)
    name = {fn.id: fn.qualified_name for fn in functions}
    return {(name[e.source], name[e.target]) for e in graph.edges if e.type == "REF"}


@pytest.mark.parametrize("key", sorted(REGISTRARS))
def test_a_registry_decorator_refers_to_what_it_registers(tmp_path: Path, key: str) -> None:
    src = (
        "from web import app\n\n\ndef build():\n"
        f"    @app.{key}('/')\n    def handler():\n        pass\n"
    )
    assert ("build", "build.handler") in refs(tmp_path, {"a.py": src})


def test_a_plain_decorator_registers_nothing(tmp_path: Path) -> None:
    src = "from web import app\n\n\ndef build():\n    @app.helper\n    def h():\n        pass\n"
    assert not refs(tmp_path, {"a.py": src})


def test_a_test_refers_to_the_fixtures_it_asks_for(tmp_path: Path) -> None:
    fixture = "import pytest\n\n\n@pytest.fixture\ndef store():\n    return 1\n"
    test = "def test_one(store):\n    assert store\n\n\ndef helper(store):\n    pass\n"
    found = refs(tmp_path, {"conftest.py": fixture, "test_a.py": test})
    assert ("test_one", "store") in found and ("helper", "store") not in found


def test_reads_of_a_name_nothing_writes_are_dropped() -> None:
    facts = [["P", ["a"], "", [], ""], ["c", 0, ["vX\tlocal"], [["vX\ta"]], {}, [], "cX\t0"]]
    assert live("X", facts) == facts[:1]


def test_flow_edges_are_facts_of_their_own_provider(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(DEFS + "def apply(h):\n    h()\n\n\ndef go():\n    apply(f)\n")
    functions, graph = load_project(tmp_path)
    got = {
        (x.provider, x.confidence)
        for p in BUILTIN
        for x in p.facts(functions, graph)
        if x.kind == "calls"
    }
    assert ("value_flow", "flow") in got
    assert ("resolver", "flow") not in got


def test_a_module_variable_named_like_a_builtin_still_carries_its_value(tmp_path: Path) -> None:
    assert ("go", "f") in one(tmp_path, "format = f\n\n\ndef go():\n    format()\n")


def _module(rng: Any, n: int, modules: int) -> str:
    """A module whose functions make, pass, store, return and call functions of others."""

    def other() -> str:
        return f"m{rng.choice([n, n, (n + 1) % modules, rng.randrange(modules)])}"

    def fn() -> str:
        return f"{other()}.f{rng.randrange(3)}"

    body = [
        "    x()",
        "    return x",
        f"    return {fn()}",
        f"    {other()}.run({fn()})",
        f"    {other()}.run(x)",
        f"    {other()}.SLOT = x",
        f"    {other()}.SLOT()",
        f"    {fn()}()()",
        f"    {fn()}({fn()})",
        f"    {other()}.Box(x).go()",
        "    y = x\n    y()",
        f"    {other()}.keep(x=x)",
        "    pass",
    ]
    out = [f"import m{k}\n" for k in range(modules)]
    out.append(f"\nSLOT = {fn() if rng.random() < 0.3 else 'None'}\n")
    for k in range(3):
        if rng.random() < 0.9:
            default = f"={fn()}" if rng.random() < 0.15 else "=None"
            lines = rng.sample(body, rng.randrange(1, 3))
            out.append(f"\n\ndef f{k}(x{default}):\n" + "\n".join(lines) + "\n")
    out.append(f"\n\ndef run({rng.choice(['h', 'h', 'g'])}=None):\n    h()\n")
    if rng.random() < 0.7:
        out.append("\n\ndef keep(x=None, **rest):\n    return x\n")
    stored = rng.choice(["self.cb", "self.cb", "self.other"])
    out.append(
        "\n\nclass Box:\n    def __init__(self, cb=None):\n"
        f"        {stored} = cb\n\n    def go(self):\n        self.cb()\n"
    )
    return "".join(out)


def test_solving_only_what_changed_equals_solving_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """100 seeded edits: rewritten, removed and restored modules."""
    import random

    from axiom.core.config import environment_settings
    from axiom.services import gnn_service

    monkeypatch.setenv("AXIOM_CACHE_DIR", str(tmp_path / "cache"))
    environment_settings.cache_clear()
    root = tmp_path / "p"
    root.mkdir()
    partial = []
    update = gnn_service.update

    def spy(load: Any, order: Any, changed: Any, state: Any) -> Any:
        found, after = update(load, order, changed, state)
        partial.append(len(found) < len(order))
        return found, after

    monkeypatch.setattr(gnn_service, "update", spy)

    def edges(cached: bool) -> set[tuple[str, str, str, str, float]]:
        functions, graph = load_project(root, use_cache=cached)
        name = {fn.id: f"{Path(fn.file_path).stem}.{fn.qualified_name}" for fn in functions}
        return {
            (name[e.source], name[e.target], e.type, e.confidence, round(e.weight, 6))
            for e in graph.edges
        }

    modules = 6
    rng = random.Random(11)
    for n in range(modules):
        (root / f"m{n}.py").write_text(_module(rng, n, modules))
    flowed = 0
    for step in range(100):
        n = rng.randrange(modules)
        path = root / f"m{n}.py"
        roll = rng.random()
        if roll < 0.05 and path.exists():
            path.unlink()
        elif roll < 0.5 or not path.exists():
            path.write_text(_module(rng, n, modules))
        else:  # one function gains a use of its own
            path.write_text(path.read_text() + f"\n\ndef e{step}(x=None):\n    m{n}.run(m{n}.f0)\n")
        got = edges(True)
        assert got == edges(False), step
        flowed += any(c in ("flow", "may") for _, _, _, c, _ in got)
    assert flowed > 80 and sum(partial) > 10
    environment_settings.cache_clear()


def test_a_class_passed_as_a_type_alias_is_any_of_the_classes_it_names(tmp_path: Path) -> None:
    """A parameter `type[Alias]`, returned through a stub class that only declares a shape."""
    impl = (
        "class H11:\n    def data_received(self, d):\n        pass\n\n\n"
        "class Tools:\n    def data_received(self, d):\n        pass\n"
    )
    use = (
        "from typing import TYPE_CHECKING, TypeAlias\n\nfrom impl import H11, Tools\n\n"
        "if TYPE_CHECKING:\n    Proto: TypeAlias = H11 | Tools\n\n\n"
        "class Mock:\n    loop: int\n\n\n"
        "def make(cls: type[Proto]) -> Mock:\n    made = cls()\n    return made\n\n\n"
        "def go(cls: type[Proto]):\n    make(cls).data_received(1)\n"
    )
    found = calls(tmp_path, {"impl.py": impl, "use.py": use})
    assert {("go", "H11.data_received"), ("go", "Tools.data_received")} <= found


# ── who reads the inferred edges ──
APPLY = "def f():\n    pass\n\n\ndef apply(h):\n    h()\n\n\ndef go():\n    apply(f)\n"


def inferred(root: Path, files: dict[str, str] | None = None) -> tuple[Any, Any, dict[str, str]]:
    """A project whose `apply -> f` is only known from the function value passed to it."""
    for name, text in (files or {"a.py": APPLY}).items():
        (root / name).write_text(text)
    functions, graph = load_project(root)
    ids = {f.qualified_name: f.id for f in functions}
    got = {(e.source, e.target): e.confidence for e in graph.edges}
    assert got[(ids["apply"], ids["f"])] == "flow"
    return functions, graph, ids


def test_test_selection_reads_inferred_edges(tmp_path: Path) -> None:
    made = APPLY + "\n\ndef make():\n    return f\n"
    test = "from a import make\n\n\ndef test_it():\n    make()()\n"
    functions, graph, ids = inferred(tmp_path, {"a.py": made, "test_a.py": test})
    found = insights.direct_impact(graph, functions, {ids["f"]}, is_test=lambda p: "test_a" in p)
    assert [t["name"] for t in found["tests"]] == ["test_it"]


def test_dead_code_liveness_reads_inferred_edges(tmp_path: Path) -> None:
    functions, graph, ids = inferred(tmp_path)
    from axiom.facts.providers import ValueFlowProvider

    asked: list[str] = []
    real = ValueFlowProvider.facts

    def spy(self: Any, fns: Any, g: Any) -> Any:
        found = list(real(self, fns, g))
        asked.extend(x.object for x in found)
        return iter(found)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ValueFlowProvider, "facts", spy)
        insights.dead_code(graph, functions, root=str(tmp_path))
    assert ids["f"] in asked


def test_the_graph_view_reads_inferred_edges_and_marks_them(tmp_path: Path) -> None:
    _, graph, ids = inferred(tmp_path)
    found = {
        (e.source, e.target): e.confidence
        for e in graph_api._edges(graph, set(graph.nodes), {"CALLS"})
    }
    assert found[(ids["apply"], ids["f"])] == "flow"


def test_risk_scoring_ignores_inferred_edges(tmp_path: Path) -> None:
    functions, graph, ids = inferred(tmp_path)
    by = {f.id: f for f in functions}
    assert ids["apply"] not in by[ids["f"]].called_by
    assert graph.nodes[ids["f"]].features["fan_in"] == 1  # `go` only passes it: a reference


def test_an_inferred_call_does_not_take_a_proven_reference_away(tmp_path: Path) -> None:
    src = (
        "import threading\n\n\ndef f():\n    pass\n\n\ndef go():\n    threading.Thread(target=f)\n"
    )
    (tmp_path / "a.py").write_text(src)
    functions, graph = load_project(tmp_path)
    ids = {fn.qualified_name: fn.id for fn in functions}
    assert graph.callers(ids["f"]) == [ids["go"]]
    assert [(e.type, e.confidence) for e in graph.edges_for(Use.RISK)] == [("REF", "exact")]
    assert [e.type for e in graph.call_edges(Use.BLAST)] == ["CALLS"]
    assert [e.type for e in graph.call_edges(Use.TESTS)] == ["CALLS"]


def test_blast_radius_follows_inferred_calls(tmp_path: Path) -> None:
    _, graph, ids = inferred(tmp_path)
    assert ids["apply"] in graph.callers(ids["f"])
    reach = get_predictor().predict_blast_radius(graph, ids["f"])
    assert ids["apply"] in {r["function_id"] for r in reach}


def test_a_mere_mention_is_not_in_the_blast_radius(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def f():\n    return 1\n\n\ndef table():\n    return [f]\n")
    functions, graph = load_project(tmp_path)
    ids = {fn.qualified_name: fn.id for fn in functions}
    assert [e.type for e in graph.edges] == ["REF"]
    assert graph.callers(ids["f"]) == []  # `f` failing does not break `table`


def test_taint_paths_ignore_inferred_edges(tmp_path: Path) -> None:
    assert not takes(Use.TAINT, "flow") and not takes(Use.TAINT, "may")
    _, graph, ids = inferred(tmp_path)
    assert (ids["apply"], ids["f"]) not in {
        (e.source, e.target) for e in graph.edges_for(Use.TAINT)
    }


def test_metrics_ignore_inferred_edges(tmp_path: Path) -> None:
    # `f` calls `apply` by name; `apply` reaches `f` only through the value: a cycle if read
    src = "def f():\n    apply(None)\n\n\ndef apply(h):\n    h()\n\n\ndef go():\n    apply(f)\n"
    _, graph, _ = inferred(tmp_path, {"a.py": src})
    assert not insights.cycles(graph, level="function")


VISITOR = (
    "class Visitor:\n    def visit(self, node):\n        return self.find(node)(node)\n\n"
    "    def find(self, node):\n        return getattr(self, {name}, None)\n\n"
    "    def other(self, node):\n        pass\n\n\n"
    "class Writer(Visitor):\n"
    + "".join(f"    def visit_k{n}(self, node):\n        pass\n\n" for n in range(CAP + 8))
    + "\nclass Stranger:\n    def visit_k0(self, node):\n        pass\n"
)


@pytest.mark.parametrize("name", ['f"visit_{node}"', '"visit_" + node', '"visit_%s" % node'])
def test_a_method_looked_up_by_a_built_name_is_any_with_that_start(
    tmp_path: Path, name: str
) -> None:
    found = {t for s, t in calls(tmp_path, {"a.py": VISITOR.format(name=name)}) if "visit" in s}
    # more of them than one value may otherwise hold, and no method of an unrelated class
    assert {f"Writer.visit_k{n}" for n in range(CAP + 8)} <= found
    assert not found & {"Stranger.visit_k0", "Visitor.other"}


@pytest.mark.parametrize("name", ["node", 'f"{node}"', 'f"_{node}"'])
def test_a_name_with_no_fixed_start_finds_nothing(tmp_path: Path, name: str) -> None:
    found = calls(tmp_path, {"a.py": VISITOR.format(name=name)})
    assert not any(t.startswith("Writer.") for _, t in found)


def test_getattr_with_a_plain_name_is_the_attribute(tmp_path: Path) -> None:
    body = (
        "class A:\n    def run(self):\n        pass\n\n    def stop(self):\n        pass\n\n"
        "    def go(self):\n        getattr(self, 'run')()\n\n\n"
        "def other(a: A):\n    getattr(a, 'missing', f)()\n"
    )
    found = one(tmp_path, body)
    assert ("A.go", "A.run") in found and ("A.go", "A.stop") not in found
    assert ("other", "f") in found


@pytest.mark.parametrize(
    "table",
    [
        "TABLE = {'a': f}\n",
        "TABLE = {\n    'a': f,  # first\n    'b': 'g',\n}\n",
        "TABLE: dict[str, object] = {\n    'a': [f],\n}\n",
        "TABLE = (\n    f,\n)\n",
    ],
)
def test_a_module_or_class_table_holds_the_functions_it_names(tmp_path: Path, table: str) -> None:
    (tmp_path / "m").mkdir()
    module = one(tmp_path / "m", f"{table}\n\ndef go(k):\n    TABLE[k]()\n")
    assert ("go", "f") in module and ("go", "g") not in module
    inside = "".join(f"    {line}\n" for line in table.splitlines())
    (tmp_path / "c").mkdir()
    body = (
        f"class C:\n{inside}\n    def go(self, k):\n        for h in self.TABLE:\n            h()\n"
    )
    held = one(tmp_path / "c", body)
    assert ("C.go", "f") in held and ("C.go", "g") not in held


def test_a_large_table_is_still_followed(tmp_path: Path) -> None:
    names = [f"h{n}" for n in range(CAP + 5)]
    defs = "".join(f"def {n}():\n    pass\n\n\n" for n in names)
    body = f"{defs}TABLE = [{', '.join(names)}]\n\n\ndef go(k):\n    TABLE[k]()\n"
    assert {("go", n) for n in names} <= one(tmp_path, body)


def test_a_table_of_data_names_no_function(tmp_path: Path) -> None:
    body = "TABLE = {'f': 1, 'x': len, **{}}\nBROKEN = [\n    f'{f}',\n]\n\n\ndef go(k):\n    TABLE[k]()\n"
    assert not {t for s, t in one(tmp_path, body) if s == "go"}


OBJ = "class T:\n    def {method}:\n        return 1\n\n\n"


@pytest.mark.parametrize(
    ("method", "use"),
    [
        ("__bool__(self)", "if x:\n        pass"),
        ("__bool__(self)", "while x:\n        break"),
        ("__bool__(self)", "return x or 1"),
        ("__bool__(self)", "return 1 if x else 2"),
        ("__bool__(self)", "return not x"),
        ("__bool__(self)", "assert x"),
        ("__bool__(self)", "return [y for y in z if x]"),
        ("__len__(self)", "if x and z:\n        pass"),  # no __bool__: the length decides
        ("__ne__(self, o)", "return x != z"),
        ("__eq__(self, o)", "return x != z"),
        ("__repr__(self)", "return f'{x}'"),
        ("__str__(self)", "return '%s' % x"),
        ("__str__(self)", "return '{}'.format(x)"),
        ("__radd__(self, o)", "return z + x"),
        ("__iadd__(self, o)", "x += z"),
        ("__add__(self, o)", "x += z"),
        ("__hash__(self)", "return z[x]"),
        ("__hash__(self)", "z.add(x)"),
        ("__iter__(self)", "yield from x"),
        ("__copy__(self)", "return copy.copy(x)"),
        ("__deepcopy__(self, memo)", "return deepcopy(x)"),
    ],
)
def test_syntax_runs_the_special_method(tmp_path: Path, method: str, use: str) -> None:
    source = "import copy\nfrom copy import deepcopy\n\n\n" + OBJ.format(method=method)
    links = calls(tmp_path, {"a.py": source + f"def go(x: T, z):\n    {use}\n"})
    assert ("go", f"T.{method.partition('(')[0]}") in links


def test_a_truth_test_of_something_else_runs_nothing(tmp_path: Path) -> None:
    source = (
        OBJ.format(method="__bool__(self)")
        + "def go(x: T, z):\n    if z or x.n > 1:\n        pass\n"
    )
    assert calls(tmp_path, {"a.py": source}) == set()


def test_items_of_a_set_are_hashed(tmp_path: Path) -> None:
    source = (
        OBJ.format(method="__hash__(self)") + "def go(xs: list[T]):\n    return frozenset(xs)\n"
    )
    assert ("go", "T.__hash__") in calls(tmp_path, {"a.py": source})


DESCRIPTOR = (
    "class Box:\n    def open(self):\n        pass\n\n\n"
    "class Pad:\n    def __get__(self, obj, kind) -> Box:\n        return Box()\n\n"
    "    def __set__(self, obj, value):\n        pass\n\n\n"
    "class Page:\n    pad = Pad()\n\n    def own(self):\n        return self.pad\n\n\n"
    "class Sub(Page):\n    def more(self):\n        pass\n\n\n"
)


def test_a_descriptor_runs_when_its_attribute_is_used(tmp_path: Path) -> None:
    body = "def read(p: Sub):\n    p.pad.open()\n\n\ndef write(p: Page):\n    p.pad = 1\n"
    links = calls(tmp_path, {"a.py": DESCRIPTOR + body})
    assert {("Page.own", "Pad.__get__"), ("read", "Pad.__get__"), ("write", "Pad.__set__")} <= links
    assert ("read", "Box.open") in links  # the attribute is what `__get__` returns
    assert ("write", "Pad.__get__") not in links


def test_an_object_made_in_a_class_body_has_its_type(tmp_path: Path) -> None:
    source = "class E:\n    def go(self):\n        pass\n\n\nclass C:\n    e = E()\n\n    def run(self):\n        self.e.go()\n"
    assert ("C.run", "E.go") in calls(tmp_path, {"a.py": source})


PROTOCOL = (
    "class A:\n    def __show__(self):\n        pass\n\n\n"
    "class B:\n    def __show__(self):\n        pass\n\n    def __enter__(self):\n        pass\n\n\n"
)


@pytest.mark.parametrize("use", ["x.__show__()", 'm = getattr(x, "__show__", None)\n    m()'])
def test_a_protocol_of_the_project_may_run_any_class_that_has_it(tmp_path: Path, use: str) -> None:
    links = calls(tmp_path, {"a.py": PROTOCOL + f"def go(x):\n    {use}\n"})
    assert {("go", "A.__show__"), ("go", "B.__show__")} <= links


def test_a_special_method_of_the_language_is_no_protocol(tmp_path: Path) -> None:
    links = calls(tmp_path, {"a.py": PROTOCOL + "def go(x):\n    x.__enter__()\n"})
    assert ("go", "B.__enter__") not in links


WSGI = (
    "class App:\n    def __call__(self, environ, start):\n        pass\n\n\n"
    "class Other:\n    def __call__(self, environ, begin):\n        pass\n\n\n"
    "def make():\n    def inner(environ: dict[str, int], start=(1, 2), *, more=None):\n"
    "        pass\n\n    return inner\n\n\n"
    "class Layer:\n    def __init__(self, app):\n        self.app = app\n\n"
    "    def run(self, environ, start):\n        self.app(environ, start)\n\n"
    "    def swap(self, environ, start):\n        self.app(start, environ)\n"
)


def test_an_unknown_callable_runs_what_takes_the_same_names(tmp_path: Path) -> None:
    suite = "def fake(environ, start):\n    pass\n"
    links = calls(tmp_path, {"a.py": WSGI, "tests/test_a.py": suite})
    from_layer = {b for a, b in links if a.startswith("Layer")}
    assert from_layer == {"App.__call__", "make.inner"}  # not Other, not the suite's, not `swap`


def test_a_known_callable_is_not_matched_by_names(tmp_path: Path) -> None:
    body = "import os\n\n\ndef join(a, b):\n    pass\n\n\ndef go(a, b):\n    os.link(a, b)\n    f(a, b)\n"
    assert ("go", "join") not in one(tmp_path, body)


def test_an_attribute_of_a_function_is_looked_up_with_the_cache_on(tmp_path: Path) -> None:
    body = "class K:\n    def hook(self):\n        pass\n\n\ndef go(a, b):\n    f.hook(a, b)\n"
    (tmp_path / "a.py").write_text(DEFS + body)
    load_project(tmp_path, use_cache=True)  # raised AttributeError
