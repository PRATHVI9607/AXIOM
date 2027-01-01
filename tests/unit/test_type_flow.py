# Call edges that follow from receiver types: constructors, returns, attributes, MRO, fixtures.
"""Regression tests for the type-propagation pass of the call resolver."""

from __future__ import annotations

from pathlib import Path

import pytest

from axiom.cli import load_project
from axiom.services.ast_service import ParsedFunction, is_stub


def _edges(root: Path, files: dict[str, str]) -> dict[tuple[str, str], tuple[str, str]]:
    for name, code in files.items():
        (root / name).write_text(code, encoding="utf-8")
    functions, graph = load_project(root)
    qname = {f.id: f.qualified_name for f in functions}
    return {
        (qname[e.source], qname[e.target]): (e.type, e.confidence)
        for e in graph.edges
        if e.source in qname and e.target in qname
    }


LIB = """\
import functools


class Result:
    @property
    def output(self):
        return ""


class Group:
    def command(self):
        return 1


def make() -> Result:
    return Result()


def group(f) -> Group:
    return Group()


def keep(f):
    @functools.wraps(f)
    def inner():
        return f()
    return inner


class Base:
    def hook(self):
        return 1


class Mixin:
    pass


class Svc(Mixin, Base):
    pass


class Owner:
    def __init__(self):
        self.svc = Svc()

    def go(self):
        return self.svc.hook()


shared = Group()
"""

USE = """\
import pytest

from lib import Result, Svc, group, keep, make, shared


@group
def cli():
    pass


@keep
def plain():
    pass


@pytest.fixture
def result():
    return make()


def use_decorated():
    cli.command()


def use_passthrough():
    plain()


def use_property(result):
    return result.output


def use_module_var():
    shared.command()


def use_method_less_class():
    Svc().hook()


def use_method_reference():
    s = Svc()
    return sorted([], key=s.hook)

"""


@pytest.mark.parametrize(
    ("caller", "callee", "kind"),
    [
        ("use_decorated", "Group.command", "CALLS"),
        ("use_passthrough", "plain", "CALLS"),
        ("use_property", "Result.output", "CALLS"),
        ("use_module_var", "Group.command", "CALLS"),
        ("use_method_less_class", "Base.hook", "CALLS"),
        ("Owner.go", "Base.hook", "CALLS"),
        ("use_method_reference", "Base.hook", "CALLS"),  # `sorted` runs its key
    ],
)
def test_typed_receivers_are_linked(tmp_path: Path, caller: str, callee: str, kind: str) -> None:
    edges = _edges(tmp_path, {"lib.py": LIB, "use.py": USE})
    assert edges[(caller, callee)][0] == kind
    assert edges[(caller, callee)][1] != "guess"


def test_a_class_local_to_another_function_is_not_a_candidate(tmp_path: Path) -> None:
    code = (
        "def first():\n    class Foo:\n        def __init__(self):\n            pass\n"
        "    return Foo()\n\n\n"
        "def second():\n    class Foo:\n        pass\n    foo = Foo()\n    return foo\n"
    )
    edges = _edges(tmp_path, {"m.py": code})
    assert ("first", "first.Foo.__init__") in edges
    assert ("second", "first.Foo.__init__") not in edges


def test_class_facts_survive_serialisation() -> None:
    fn = ParsedFunction(
        id="i", file_path="m.py", language="python", function_name="f", start_line=1,
        end_line=1, source_text="", bare_classes={"Svc": ["Base"]}, module_vars={"x": "Svc()"},
    )  # fmt: skip
    again = ParsedFunction.from_dict(fn.to_dict())
    assert (again.bare_classes, again.module_vars) == (fn.bare_classes, fn.module_vars)


HOOKS = """\
from typing import Protocol


class Store:
    def save(self):
        raise NotImplementedError


class Disk(Store):
    def save(self):
        return 1

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None


class Factory(Protocol):
    def __call__(self) -> Disk: ...


def persist(store: Store):
    store.save()


def scoped():
    with Disk() as disk:
        pass


def build(factory: Factory):
    factory()


def aliased(store: Disk):
    save = store.save
    save()
"""


CONSTRUCTED = """
class Base:
    def save(self):
        raise NotImplementedError


class Disk(Base):
    def save(self):
        return 1


class Conn:
    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Pooled(Conn):
    def close(self):
        return 1


def local():
    b = Base()
    b.save()


def direct():
    Base().save()


def shutdown(c: Conn):
    c.close()
"""


def test_a_constructed_receiver_or_a_working_body_reaches_no_override(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"m.py": CONSTRUCTED})
    assert ("local", "Base.save") in edges and ("direct", "Base.save") in edges
    assert ("local", "Disk.save") not in edges
    assert ("direct", "Disk.save") not in edges
    assert ("shutdown", "Conn.close") in edges
    # `except: pass` is no abstract body: the override is possible, not proven
    assert edges[("shutdown", "Pooled.close")] == ("CALLS", "may")


def test_abstract_calls_reach_overrides_and_context_managers_are_called(tmp_path: Path) -> None:
    edges = _edges(tmp_path, {"m.py": HOOKS})
    for pair in [
        ("persist", "Store.save"),
        ("persist", "Disk.save"),
        ("scoped", "Disk.__enter__"),
        ("scoped", "Disk.__exit__"),
        ("aliased", "Disk.save"),
    ]:
        assert edges[pair][0] == "CALLS" and edges[pair][1] != "guess", pair
    assert ("build", "Factory.__call__") not in edges


def test_reexports_self_rebinding_and_sent_values_are_typed(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    files = {
        "pkg/__init__.py": "from .core import *\n",
        "pkg/core.py": "class URL:\n    def copy_with(self):\n        return self\n",
        "use.py": "import pkg\nfrom typing import Generator\nfrom pkg.core import URL\n\n\n"
        "class Other:\n    def copy_with(self):\n        pass\n\n\n"
        "def rebinds():\n    url = pkg.URL()\n    url = url.copy_with()\n\n\n"
        "def flow() -> Generator[int, URL, None]:\n    got = yield 1\n    got.copy_with()\n",
    }
    edges = _edges(tmp_path, files)
    assert edges[("rebinds", "URL.copy_with")] == ("CALLS", "import")
    assert edges[("flow", "URL.copy_with")] == ("CALLS", "import")
    assert ("rebinds", "Other.copy_with") not in edges


@pytest.mark.parametrize(
    "call",
    ["lib.registry.clear()", "lib.fetch().json().get()", "lib.proxy.session.save()"],
    ids=["module attribute object", "call chain", "object reached from a module"],
)
def test_attribute_call_on_an_object_never_binds_a_module_function(
    tmp_path: Path, call: str
) -> None:
    lib = (
        "registry = {}\n\n\ndef clear():\n    pass\n\n\ndef get():\n    pass\n\n\n"
        "def fetch():\n    pass\n\n\nclass Globals:\n    def save(self):\n        pass\n"
    )
    edges = _edges(tmp_path, {"lib.py": lib, "use.py": f"import lib\n\n\ndef go():\n    {call}\n"})
    assert not {callee for _, callee in edges} & {"clear", "get", "Globals.save"}


def test_attribute_call_on_a_module_still_binds_its_function(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    files = {
        "pkg/__init__.py": "",
        "pkg/sub.py": "def clear():\n    pass\n",
        "use.py": "import pkg.sub\n\n\ndef go():\n    pkg.sub.clear()\n",
    }
    assert _edges(tmp_path, files)[("go", "clear")][0] == "CALLS"


WRONG = """\\
import pkg.ds


class Base:
    def check(self):
        raise NotImplementedError


class Sub(Base):
    def check(self):
        return 1


class Client:
    def __init__(self):
        pass


class App:
    client_class = None

    def make(self):
        cls = self.client_class
        return cls()


def constructed():
    base = Base()
    ref = base.check


def chained():
    pkg.ds.Range().to_header()
"""


def test_edges_that_cannot_happen_are_not_linked(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/__init__.py").write_text("")
    files = {
        "pkg/ds.py": "class Range:\n    def to_header(self):\n        pass\n",
        "pkg/agent.py": "class Agent:\n    def to_header(self):\n        pass\n",
        "use.py": WRONG,
    }
    edges = _edges(tmp_path, files)
    assert ("App.make", "App.__init__") not in edges  # a local `cls` is not the class
    assert ("constructed", "Sub.check") not in edges  # `Base()` is exactly a Base
    assert ("chained", "Agent.to_header") not in edges
    assert edges[("chained", "Range.to_header")][0] == "CALLS"


def test_an_object_reached_through_a_module_is_not_bound_by_name(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    files = {
        "app/__init__.py": "class Cache:\n    def clear(self):\n        pass\n",
        "app/svc.py": "registry = {}\n\n\ndef start():\n    pass\n\n\ndef clear():\n    pass\n",
        "use.py": "from app import svc\nfrom app.svc import registry\n\n\n"
        "def through_module():\n    svc.registry.clear()\n\n\n"
        "def imported_object():\n    registry.clear()\n",
    }
    edges = _edges(tmp_path, files)
    assert not [pair for pair in edges if pair[0] in ("through_module", "imported_object")]


@pytest.mark.parametrize(
    ("source", "stub"),
    [
        ("def f(self):\n    pass", True),
        ("def f(self) -> dict[str, int]: ...", True),
        (
            'async def f(\n    self, a: int = g(1, h(2))\n) -> None:\n    """Doc: x."""\n    ...',
            True,
        ),
        ("@dec\ndef f(self):\n    # why\n    raise NotImplementedError('x')", True),
        ("def f(self):\n    try:\n        g()\n    except OSError:\n        pass", False),
        ("def f(self):\n    if x:\n        return 1\n    raise NotImplementedError", False),
        ('def f(self):\n    """Only a docstring."""', False),
        ("def f(self):\n    passed = 1", False),
        ("def f(self):\n    def done():\n        pass\n    return done", False),
        ('def f(self):\n    """Use:\n\ndef g():\n    pass\n    """\n    return 1', False),
        ("@dec(\n    a=(1, 2),\n)\ndef f(self):\n    pass", True),
    ],
)
def test_only_the_first_body_statement_makes_a_method_abstract(source: str, stub: bool) -> None:
    f = ParsedFunction(
        id="x",
        file_path="m.py",
        function_name="f",
        qualified_name="C.f",
        class_name="C",
        language="python",
        source_text=source,
        start_line=1,
        end_line=source.count("\n") + 1,
    )
    assert is_stub(f) is stub


# `T` and `U` share every name, so only the type of the receiver tells them apart.
TWINS = """\
import textwrap
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Optional

import library


class T:
    size = 1

    def __call__(self):
        return print(1)

    def go(self):
        return print(1)

    @property
    def eta(self):
        return print(1)

    def __iter__(self):
        return iter([1])

    def __len__(self):
        return print(1)

    def __getitem__(self, key):
        return print(1)

    def __contains__(self, key):
        return print(1)

    def __add__(self, other):
        return print(1)


class U:
    def __call__(self):
        return print(2)

    def go(self):
        return print(2)

    def __iter__(self):
        return iter([2])

    def __len__(self):
        return print(2)


def make(x) -> T:
    return x


def many() -> list[T]:
    return []


def each() -> Iterator[T]:
    yield T()


@contextmanager
def opened() -> Iterator[T]:
    yield T()


"""


@pytest.mark.parametrize(
    ("code", "callee"),
    [
        # an object that is called
        ("def run(t: T):\n    return t()\n", "T.__call__"),
        ("def run(x):\n    t = make(x)\n    return t()\n", "T.__call__"),
        ("class run:\n    t: T\n\n    def go(self):\n        return self.t()\n", "T.__call__"),
        (
            "class run:\n    def __init__(self, x):\n        self.t: T = x\n\n"
            "    def go(self):\n        return self.t()\n",
            "T.__call__",
        ),
        # what a container holds
        ("def run(ts: list[T]):\n    for t in ts:\n        t.go()\n", "T.go"),
        ("def run(ts: Sequence[T] | None):\n    return [t.go() for t in ts or []]\n", "T.go"),
        ("def run(ts: 'tuple[T, ...]'):\n    return ts[0].go()\n", "T.go"),
        ("def run(ts: list[T]):\n    for i, t in enumerate(ts):\n        t.go()\n", "T.go"),
        ("def run(ts: dict[str, T]):\n    for k, t in ts.items():\n        t.go()\n", "T.go"),
        ("def run(ts: dict[str, T]):\n    for t in ts.values():\n        t.go()\n", "T.go"),
        ("def run(ts: dict[str, T]):\n    ts['a'].go()\n", "T.go"),
        ("def run(ts: dict[str, T]):\n    ts.get('a').go()\n", "T.go"),
        ("def run():\n    for t in many()[1:]:\n        t.go()\n", "T.go"),
        ("def run():\n    for t in sorted(many()):\n        t.go()\n", "T.go"),
        ("def run():\n    for t in each():\n        t.go()\n", "T.go"),
        ("def run():\n    with opened() as t:\n        t.go()\n", "T.go"),
        ("def run():\n    ts = [T(), T()]\n    for t in ts:\n        t.go()\n", "T.go"),
        ("def run(x):\n    ts = {k: make(k) for k in x}\n    ts['a'].go()\n", "T.go"),
        ("class run:\n    ts: list[T]\n\n    def go(self):\n        self.ts.pop().go()\n", "T.go"),
        # what runs without being named
        ("def run(t: T):\n    return t.eta\n", "T.eta"),
        ("def run(t: T):\n    for x in t:\n        print(x)\n", "T.__iter__"),
        ("def run(t: T):\n    return dict(t)\n", "T.__iter__"),
        ("def run(t: T):\n    return len(t)\n", "T.__len__"),
        ("def run(t: T):\n    return t['a']\n", "T.__getitem__"),
        ("def run(t: T):\n    return 1 in t\n", "T.__contains__"),
        ("def run(t: T):\n    return t + 1\n", "T.__add__"),
    ],
)
def test_the_type_of_the_receiver_decides(tmp_path: Path, code: str, callee: str) -> None:
    edges = _edges(tmp_path, {"m.py": TWINS + code})
    found = {(s, t): e for (s, t), e in edges.items() if s in ("run", "run.go")}
    assert found.get(("run", callee)) or found.get(("run.go", callee)), found
    kind, confidence = found.get(("run", callee)) or found[("run.go", callee)]
    assert kind == "CALLS" and confidence in ("exact", "import", "flow")
    assert not [t for _, t in found if t.startswith("U.")]


@pytest.mark.parametrize(
    "code",
    [
        "def run(ts: list[int]):\n    for t in ts:\n        t.go()\n",
        "def run(ts):\n    for t in ts:\n        t.go()\n",
        "def run(d: dict[T, int]):\n    for t in d.values():\n        t.go()\n",
        "def run(t: T):\n    return t.size\n",
        "def run(len, t: T):\n    return len(t)\n",  # a parameter, not the builtin
        "class run:\n    t: int\n\n    def go(self):\n        return self.t()\n",
    ],
)
def test_an_unknown_receiver_proves_nothing(tmp_path: Path, code: str) -> None:
    edges = _edges(tmp_path, {"m.py": TWINS + code})
    sure = {t for (s, t), (_, c) in edges.items() if s in ("run", "run.go") and c != "guess"}
    assert not sure


def test_a_project_class_named_like_a_container_is_that_class(tmp_path: Path) -> None:
    src = (
        "class T:\n    def go(self):\n        return print(1)\n\n\n"
        "class Collection:\n    def go(self):\n        return print(2)\n\n\n"
        "def run(c: Collection[T]):\n    c.go()\n"
    )
    edges = _edges(tmp_path, {"m.py": src})
    assert {t for s, t in edges if s == "run"} == {"Collection.go"}


def test_a_library_may_call_back_what_it_is_given(tmp_path: Path) -> None:
    src = TWINS + (
        "class Wrapper(textwrap.TextWrapper):\n    def _split(self, c):\n        return print(c)\n"
        "\n\ndef inherited():\n    return Wrapper().fill('x')\n"
        "\n\ndef handed(t: T):\n    library.visit(t)\n"
        "\n\ndef stored(t: T, out: list[T]):\n    out.append(t)\n"
    )
    edges = _edges(tmp_path, {"m.py": src})
    assert edges[("inherited", "Wrapper._split")] == ("CALLS", "may")
    assert edges[("handed", "T.go")] == ("CALLS", "may")
    assert not [t for s, t in edges if s == "stored"]  # a list calls nothing


def test_every_definition_of_a_redefined_name_may_run(tmp_path: Path) -> None:
    src = (
        "def run(x):\n    if x:\n        def one(v):\n            return print(1)\n"
        "    else:\n        def one(v):\n            return print(2)\n    return one(x)\n"
    )
    (tmp_path / "m.py").write_text(src, encoding="utf-8")
    functions, graph = load_project(tmp_path)
    run = next(f.id for f in functions if f.function_name == "run")
    ends = {e.target for e in graph.edges if e.source == run and e.confidence == "may"}
    assert ends == {f.id for f in functions if f.function_name == "one"} and len(ends) == 2


def test_assigning_a_property_runs_its_setter_and_deleting_its_deleter(tmp_path: Path) -> None:
    code = (
        "class A:\n"
        "    @property\n    def x(self):\n        return read()\n\n"
        "    @x.setter\n    def x(self, v):\n        write()\n\n"
        "    @x.deleter\n    def x(self):\n        drop()\n\n"
        "    def set(self):\n        self.x = 1\n\n"
        "    def remove(self):\n        del self.x\n\n"
        "    def get(self):\n        return self.x\n\n\n"
        "def read():\n    pass\n\n\ndef write():\n    pass\n\n\ndef drop():\n    pass\n"
    )
    (tmp_path / "a.py").write_text(code)
    functions, graph = load_project(tmp_path)
    by_id = {f.id: f for f in functions}
    ran = {
        by_id[e.source].function_name: by_id[e.target].decorators[0]
        for e in graph.edges
        if by_id[e.target].function_name == "x" and e.type == "CALLS"
    }
    assert ran == {"set": "@x.setter", "remove": "@x.deleter", "get": "@property"}


POSSIBLE = (
    "class A:\n    def push(self):\n        pass\n\n\n"
    "class B:\n    def push(self):\n        pass\n\n\n"
)


@pytest.mark.parametrize(
    "body",
    [
        "def go(cache):\n    a = cache.get(1)\n    if a is None:\n        a = A()\n    a.push()\n",
        "def go(some: tuple[A, int]):\n    for a in some:\n        a.push()\n",
        "def go(k):\n    a = A()\n\n    def inner(v, a=a):\n        a.push()\n\n    inner(k)\n",
    ],
)
def test_one_typed_binding_makes_a_call_possible_not_certain(tmp_path: Path, body: str) -> None:
    found = {k: v for k, v in _edges(tmp_path, {"a.py": POSSIBLE + body}).items() if "push" in k[1]}
    assert {t for _, t in found} == {"A.push"}
    assert {conf for _, conf in found.values()} == {"may"}


def test_bindings_that_agree_stay_certain(tmp_path: Path) -> None:
    body = "def go(k):\n    a = A()\n    if k:\n        a = A()\n    a.push()\n"
    assert _edges(tmp_path, {"a.py": POSSIBLE + body})[("go", "A.push")][1] != "may"
