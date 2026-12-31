# Call edges that follow from receiver types: constructors, returns, attributes, MRO, fixtures.
"""Regression tests for the type-propagation pass of the call resolver."""

from __future__ import annotations

from pathlib import Path

import pytest

from axiom.cli import load_project
from axiom.services.ast_service import ParsedFunction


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
