# A cached run must produce the graph a cold run produces, before and after edits.
"""Tests for the per-file cache of the call resolver."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from axiom.cli import load_project
from axiom.core.config import environment_settings
from axiom.services.gnn_service import _Resolver

FILES = {
    "lib.py": "class Base:\n    def save(self):\n        raise NotImplementedError\n\n\n"
    "class Disk(Base):\n    def save(self):\n        return 1\n\n\n"
    "class Other:\n    def save(self):\n        return 2\n",
    "make.py": "from lib import Base, Disk, Other\n\n\ndef make():\n    return Disk()\n",
    "use.py": "from make import make\n\n\ndef go():\n    make().save()\n",
    "far.py": "from lib import Base\n\n\ndef run(store: Base):\n    store.save()\n",
}


def _graph(root: Path, use_cache: bool) -> tuple[list[Any], list[tuple[str, str]]]:
    functions, graph = load_project(root, use_cache=use_cache)
    name = {f.id: f.qualified_name for f in functions}
    edges = [(e.source, e.target, e.type, e.weight, e.confidence) for e in graph.edges]
    return edges, sorted((name[s], name[t]) for s, t, *_ in edges)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AXIOM_CACHE_DIR", str(tmp_path / "cache"))
    from axiom.core.config import environment_settings

    environment_settings.cache_clear()
    root = tmp_path / "project"
    root.mkdir()
    for name, code in FILES.items():
        (root / name).write_text(code, encoding="utf-8")
    yield root
    environment_settings.cache_clear()


def test_cached_runs_equal_cold_runs_through_edits(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cold = _graph(project, use_cache=False)
    assert ("go", "Disk.save") in cold[1]
    assert _graph(project, use_cache=True) == cold  # fills the cache

    resolved: list[str] = []
    calls = _Resolver.calls

    def spy(self: _Resolver, i: int) -> None:
        resolved.append(self.functions[i].qualified_name)
        calls(self, i)

    monkeypatch.setattr(_Resolver, "calls", spy)
    assert _graph(project, use_cache=True) == cold
    assert resolved == []  # nothing changed: nothing resolved again

    # a body-only edit: what `make` returns changes what `go`, in another file, calls
    make = project / "make.py"
    make.write_text(make.read_text().replace("return Disk()", "return Other()"), encoding="utf-8")
    edited = _graph(project, use_cache=True)
    assert set(resolved) == {"make", "go"}  # the edited function and its reader only
    assert ("go", "Other.save") in edited[1]
    assert edited == _graph(project, use_cache=False)

    # a new definition: only functions that looked its name up are resolved again
    make.write_text(make.read_text() + "\n\ndef unrelated():\n    pass\n", encoding="utf-8")
    resolved.clear()
    edited = _graph(project, use_cache=True)
    assert set(resolved) == {"unrelated"}
    assert edited == _graph(project, use_cache=False)


@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("lib.py", "class Other:", "def save():\n    pass\n\n\nclass Other:"),  # same name added
        ("lib.py", "    def save(self):\n        return 1", "    pass"),  # override removed
        (
            "use.py",
            "def go():",
            "def helper():\n    pass\n\n\ndef go():\n    helper()\n    later()",
        ),
        ("make.py", "def make():", "def later():\n    pass\n\n\ndef make():"),  # a miss appears
        ("lib.py", "class Disk(Base):", "class Disk:"),  # a base goes away
    ],
)
def test_added_and_removed_definitions_reach_the_functions_that_looked(
    project: Path, file: str, old: str, new: str
) -> None:
    use = project / "use.py"
    use.write_text(use.read_text() + "    later()\n", encoding="utf-8")  # defined nowhere yet
    before = _graph(project, use_cache=True)
    path = project / file
    path.write_text(path.read_text().replace(old, new), encoding="utf-8")
    edited = _graph(project, use_cache=True)
    assert edited == _graph(project, use_cache=False)
    path.write_text(path.read_text().replace(new, old), encoding="utf-8")
    assert _graph(project, use_cache=True)[1] == before[1]


def test_an_edit_to_an_abstract_body_reaches_its_callers(project: Path) -> None:
    _graph(project, use_cache=True)
    lib = project / "lib.py"
    lib.write_text(
        lib.read_text().replace("raise NotImplementedError", "return 0"), encoding="utf-8"
    )
    edited = _graph(project, use_cache=True)
    functions, graph = load_project(project, use_cache=True)
    name = {f.id: f.qualified_name for f in functions}
    how = {(name[e.source], name[e.target]): e.confidence for e in graph.edges}
    # no longer abstract: the override is possible, not what surely runs
    assert how[("run", "Disk.save")] == "may" and how[("run", "Base.save")] != "may"
    assert edited == _graph(project, use_cache=False)


def test_a_body_edit_two_reads_away_invalidates_the_caller(project: Path) -> None:
    (project / "deep.py").write_text(
        "from lib import Disk, Other\n\n\ndef inner():\n    return Disk()\n\n\n"
        "def outer():\n    return inner()\n\n\ndef first():\n    outer().save()\n\n\n"
        "def second():\n    outer().save()\n",
        encoding="utf-8",
    )
    _graph(project, use_cache=True)
    deep = project / "deep.py"
    deep.write_text(deep.read_text().replace("return Disk()", "return Other()"), encoding="utf-8")
    edited = _graph(project, use_cache=True)
    assert ("second", "Other.save") in edited[1]  # through the memoised type of `outer`
    assert edited == _graph(project, use_cache=False)


STAR_CYCLE = {
    "a.py": "from b import *\nfrom c import *\n\n\ndef first():\n    q = N()\n    return q.m\n",
    "b.py": "from a import *\n\n\ndef use():\n    obj = N()\n    return obj.m\n",
    "c.py": "class N:\n    def m(self):\n        return 1\n\n\n"
    "class Other:\n    def m(self):\n        return 2\n",
}


def test_an_import_cycle_never_makes_the_answer_depend_on_the_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXIOM_CACHE_DIR", str(tmp_path / "cache"))
    environment_settings.cache_clear()
    root = tmp_path / "p"
    root.mkdir()
    for name, text in STAR_CYCLE.items():
        (root / name).write_text(text)

    def edges(cached: bool) -> list[tuple[str, str, str]]:
        functions, graph = load_project(root, use_cache=cached)
        names = {f.id: f.qualified_name for f in functions}
        return sorted((names[e.source], names[e.target], e.confidence) for e in graph.edges)

    cold = edges(False)
    assert ("first", "N.m", "import") in cold and ("use", "N.m", "import") in cold
    assert edges(True) == cold
    (root / "b.py").write_text(STAR_CYCLE["b.py"] + "    return obj\n")
    assert edges(True) == edges(False)


def test_removed_and_renamed_functions_leave_nothing_in_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AXIOM_CACHE_DIR", str(tmp_path / "cache"))
    environment_settings.cache_clear()
    root = tmp_path / "p"
    root.mkdir()
    (root / "b.py").write_text("def helper():\n    pass\n\n\ndef keep():\n    helper()\n")
    sizes = []
    for k in range(6):
        (root / "a.py").write_text(
            f"import b\n\n\nclass C{k}:\n    def fn{k}(self):\n        b.helper()\n"
            f"        self.fn{k}()\n\n\ndef g{k}():\n    C{k}().fn{k}()\n"
        )
        load_project(root, use_cache=True)
        (stored,) = [p for p in (tmp_path / "cache").rglob("*") if len(p.name) == 64 and _stored(p)]
        graph, keys = _stored(stored)
        sizes.append(len(graph))
        assert not [keys[int(n)] for n in graph if f"fn{k - 1}" in keys[int(n)]]
    assert max(sizes) == sizes[0], sizes


def _stored(path: Path) -> tuple[dict[str, str], list[str]] | None:
    try:
        stored = json.loads(path.read_bytes())
    except ValueError:
        return None
    return (stored["graph"], stored["keys"]) if "graph" in stored else None


@pytest.mark.parametrize(
    ("before", "after", "callee"),
    [
        (
            "    def visit_a(self):\n        pass\n",
            "    def visit_b(self):\n        pass\n",
            "B.visit_b",
        ),
        ("    T = {\n        'a': old,\n    }\n", "    T = {\n        'a': new,\n    }\n", "new"),
        ("    other = 1\n", "    T = [new]\n", "new"),
    ],
)
def test_an_edited_table_or_family_reaches_the_function_that_looks_in_it(
    project: Path, before: str, after: str, callee: str
) -> None:
    (project / "base.py").write_text(
        "class B:\n    T = None\n\n    def go(self, k):\n"
        "        getattr(self, f'visit_{k}')()\n        self.T[k]()\n"
    )
    text = (
        "import base\n\n\ndef old():\n    pass\n\n\ndef new():\n    pass\n\n\n"
        "class B(base.B):\n{}\n    def last(self):\n        pass\n"
    )
    (project / "sub.py").write_text(text.format(before))
    _graph(project, use_cache=True)
    (project / "sub.py").write_text(text.format(after))
    warm = _graph(project, use_cache=True)
    assert warm == _graph(project, use_cache=False)
    assert ("B.go", callee) in warm[1]


def test_an_edit_keeps_what_an_enclosing_function_was_given(project: Path) -> None:
    """`inner` calls what the callers of `outer` passed: editing `inner` must ask them again."""
    wrap = "def outer(app):\n    def inner():\n        app({})\n\n    return inner\n"
    (project / "wrap.py").write_text(wrap.format(""))
    (project / "give.py").write_text(
        "from wrap import outer\n\n\ndef end(cb=None):\n    pass\n\n\ndef go():\n    outer(end)\n"
    )
    assert ("outer.inner", "end") in _graph(project, use_cache=True)[1]
    (project / "wrap.py").write_text(wrap.format("go") + "\n\ndef go():\n    pass\n")
    cold = _graph(project, use_cache=False)
    assert ("outer.inner", "end") in cold[1]
    assert _graph(project, use_cache=True) == cold


def test_a_changed_signature_reaches_the_calls_it_now_matches(project: Path) -> None:
    (project / "app.py").write_text("class App:\n    def __call__(self, env, go):\n        pass\n")
    (project / "run.py").write_text("def serve(app, env, start):\n    app(env, start)\n")
    assert ("serve", "App.__call__") not in _graph(project, use_cache=True)[1]
    for name, linked in (("start", True), ("stop", False)):
        (project / "app.py").write_text(
            f"class App:\n    def __call__(self, env, {name}):\n        pass\n"
        )
        cached = _graph(project, use_cache=True)
        assert cached == _graph(project, use_cache=False)
        assert (("serve", "App.__call__") in cached[1]) is linked
