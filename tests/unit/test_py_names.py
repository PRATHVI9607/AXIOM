# Unit tests of the scoping rules dead code uses, each once a live or dead function judged wrong.
from __future__ import annotations

from pathlib import Path

import pytest

from axiom.services import insights
from axiom.services.ast_service import collect_source_files, get_parser
from axiom.services.gnn_service import get_gnn
from axiom.services.py_names import imports_of, names_of, standard_base_calls, strings_of
from tests.conftest import write_files


def dead(root: Path, files: dict[str, str]) -> dict[str, str]:
    """qualified name -> band of what is reported for a project."""
    write_files(root, files)
    fns = [f for p in collect_source_files(str(root)) for f in get_parser().parse_file(p)]
    rows = insights.dead_code(get_gnn().build_graph(fns), fns, root=str(root))
    return {r["qualified_name"].split("::")[-1]: r["confidence"] for r in rows}


def test_names_follow_python_scopes() -> None:
    n = names_of(
        "def f(arg, d=default):\n    local = glob\n    from m import late\n"
        "    def inner():\n        return local, arg, deep\n"
        "    return inner() + self.own + obj.attr + json.a.load + getattr(x, 'dyn')\n"
    )
    assert n is not None
    assert {"default", "glob", "inner", "deep"} <= n.plain and not {"arg", "local"} & n.plain
    assert n.own == {"own"} and n.imported == {"late"}
    assert {("obj", "attr"), ("json", "load"), ("", "dyn")} <= n.attrs
    assert names_of("def f(:\n") is None


def test_imports_and_strings_of_a_file() -> None:
    text = (
        "import os.path, json as j\nfrom .a import (b as c,\n    d)\nfrom e import *\n"
        'def f():\n    """doc word"""\n    # word\n    return "a word"\n'
    )
    assert imports_of(text) == {
        "os": ("os.path", ""), "j": ("json", ""), "c": (".a", "b"), "d": (".a", "d"),
        "*": ("e", "*"),
    }  # fmt: skip
    assert strings_of(text, {"word", "doc"}) == {"word": [8]}
    assert strings_of("def f(:", {"word"}) is None


@pytest.mark.parametrize(
    "base,method,calls",
    [
        (("abc", "ABC"), "_own", False), (("typing", "NamedTuple"), "_own", False),
        (("typing", "NamedTuple"), "count", True), (("typing", "IO"), "readable", True),
        (("typing", "Dict"), "update", True), (("enum", "Enum"), "_own", False),
        (("ast", "NodeVisitor"), "visit_Call", True), (("threading", "Thread"), "run", True),
        (("vendor", "Thing"), "_own", None), (("abc", "Missing"), "_own", None),
    ],
)  # fmt: skip
def test_what_a_standard_base_may_call(base, method, calls) -> None:
    assert standard_base_calls(*base, method) is calls


def test_a_name_of_something_else_keeps_nothing_alive(tmp_path: Path) -> None:
    got = dead(tmp_path, {
        "a.py": "def _width(x):\n    return x\n\ndef load(x):\n    return x\n\n"
                "class A:\n    def _close(self):\n        return 1\n",
        "b.py": "import json\n\nclass B:\n    def go(self):\n        _width = len\n"
                "        return _width('x'), json.load(self), self._close\n\n"
                "def main():\n    return B().go()\n",
    })  # fmt: skip
    assert got == {"_width": "high", "load": "high", "A._close": "high"}


def test_what_those_names_can_mean_stays_alive(tmp_path: Path) -> None:
    """A mixin calls its sibling, a base its subclass, an untyped receiver anything."""
    assert dead(tmp_path, {
        "a.py": "class Mixin:\n    def go(self):\n        return self._sibling(), self._below()\n\n"
                "class Other:\n    def _sibling(self):\n        return 1\n",
        "b.py": "from a import Mixin, Other\n\nclass C(Mixin, Other):\n"
                "    def _below(self):\n        return 2\n\n    def _any(self):\n        return 3\n\n"
                "def _renamed():\n    return 4\n",
        "c.py": "from b import C, _renamed as r\n\ndef main(x):\n"
                "    return C().go(), x._any(), r()\n",
    }) == {}  # fmt: skip


def test_unused_property_and_its_setter_are_reported(tmp_path: Path) -> None:
    """Regression: every property counted as an entry point."""
    got = dead(tmp_path, {"a.py": (
        "class A:\n    @property\n    def _old(self):\n        return 1\n\n"
        "    @_old.setter\n    def _old(self, v):\n        pass\n\n"
        "    @property\n    def _new(self):\n        return 2\n\n"
        "def main():\n    return A()._new\n")})  # fmt: skip
    assert got == {"A._old": "high"}


def test_base_imported_under_an_alias_is_ours(tmp_path: Path) -> None:
    """Regression: `Response as _Base` and `base.Schema` counted as unknown outside classes, and
    a module of the package named like a standard one hid the standard one."""
    got = dead(tmp_path, {
        "p/__init__.py": "", "p/abc.py": "def main():\n    return 0\n",
        "p/base.py": "from abc import ABC\n\nclass R(ABC):\n    def main(self):\n        return 1\n",
        "p/one.py": "from .base import R as _R\n\nclass R(_R):\n    def _a(self):\n        return 1\n",
        "p/two.py": "from p import base\nimport vendor\n\nclass T(base.R):\n"
                    "    def _b(self):\n        return 1\n\n"
                    "class V(vendor.R):\n    def _c(self):\n        return 1\n",
    })  # fmt: skip
    assert got == {"R._a": "high", "T._b": "high", "V._c": "low"}


def test_lookup_by_name_needs_the_name_from_somewhere(tmp_path: Path) -> None:
    """Regression: getattr(self.file, "x") made the whole class a dynamic one."""
    source = (
        "class A:\n    def _gone(self):\n        return 1\n\n    def _listed(self):\n        return 2\n\n"  # named at import: in use
        "    def go(self, k):\n        return {}\n\nNAMES = ['_listed']\n\n"
        "def main(k):\n    return A().go(k)\n"
    )
    assert dead(tmp_path / "x", {"a.py": source.format("getattr(self.file, 'name')")}) == {"A._gone": "high"}  # fmt: skip
    assert dead(tmp_path / "y", {"a.py": source.format("getattr(self, k)")}) == {"A._gone": "medium"}  # fmt: skip


def test_hooks_a_library_or_the_runtime_calls_are_entries(tmp_path: Path) -> None:
    """Regression: _repr_html_, IIFEs, schema keys and C macros were reported, some as high."""
    assert dead(tmp_path, {
        "a.py": "class A:\n    def _repr_html_(self):\n        return ''\n",
        "b.js": "(function applyTheme() {\n  return 1;\n})();\n"
                "const schema = {\n  results: wrap(other, (x) => x.y),\n};\nuse(schema);\n",
        "c.c": "TRACEPOINT_PROBE(syscalls, sys_enter) {\n  return 0;\n}\n",
    }) == {}  # fmt: skip


def test_prose_about_a_private_function_is_no_use(tmp_path: Path) -> None:
    got = dead(tmp_path, {
        "a.py": "# _old is gone soon\ndef _old():\n    return 1\n\ndef shown():\n    return 2\n",
        "README.md": "`_old` was replaced. Call `shown`.\n", "x.html": "{{ other }}",
    })  # fmt: skip
    assert got == {"_old": "high", "shown": "low"}


def test_a_hash_in_a_string_is_no_comment(tmp_path: Path) -> None:
    """Regression: the call after "#%.2x" vanished with the comment and its function was high."""
    assert dead(tmp_path, {"a.py": (
        "def _rgb(h):\n    return h, h\n\n"
        "class Bar:\n    colors = ['#%.2x%.2x' % _rgb(h) for h in range(9)]\n\n"
        "def _old():\n    return 1  # _old, it's _gone\n")}) == {"_old": "high"}  # fmt: skip


@pytest.mark.parametrize("name", ["f'_process_{k}'", "'_process_%s' % k", "'_process_' + k",
                                  "'_process_{}'.format(k)"])  # fmt: skip
def test_a_name_built_for_getattr_reaches_all_it_can_mean(tmp_path: Path, name: str) -> None:
    """Regression: eleven methods in use, looked up by prefix, were all listed."""
    source = (
        "class V:\n    def _process_name(self):\n        return 1\n\n"
        f"    def go(self, k):\n        return getattr(self, {name})()\n\n"
    )
    assert dead(tmp_path / "x", {"a.py": source + "def main(k):\n    return V().go(k)\n"}) == {}
    # nothing live builds the name: a candidate again, but never more than a low one
    assert dead(tmp_path / "y", {"a.py": source})["V._process_name"] == "low"
