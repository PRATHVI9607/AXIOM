# Call edges that follow from receiver types: constructors, returns, attributes, MRO, fixtures.
"""Regression tests for the type-propagation pass of the call resolver."""

from __future__ import annotations

from pathlib import Path

import pytest

from axiom.cli import load_project
from axiom.services.ast_service import ParsedFunction
from axiom.services.gnn_service import _is_stub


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
        ("use_property", "Result.output", "REF"),
        ("use_module_var", "Group.command", "CALLS"),
        ("use_method_less_class", "Base.hook", "CALLS"),
        ("Owner.go", "Base.hook", "CALLS"),
        ("use_method_reference", "Base.hook", "REF"),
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
    assert ("shutdown", "Pooled.close") not in edges  # `except: pass` is not an abstract body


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
    assert _is_stub(f) is stub
