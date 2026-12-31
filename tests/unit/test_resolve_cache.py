# A cached run must produce the graph a cold run produces, before and after edits.
"""Tests for the per-file cache of the call resolver."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from axiom.cli import load_project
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
    from axiom.core.config import get_settings

    get_settings.cache_clear()
    root = tmp_path / "project"
    root.mkdir()
    for name, code in FILES.items():
        (root / name).write_text(code, encoding="utf-8")
    yield root
    get_settings.cache_clear()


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

    # a new definition can change any lookup: everything is resolved again
    make.write_text(make.read_text() + "\n\ndef extra():\n    pass\n", encoding="utf-8")
    resolved.clear()
    assert _graph(project, use_cache=True) == _graph(project, use_cache=False)
    assert "run" in resolved


def test_an_edit_to_an_abstract_body_reaches_its_callers(project: Path) -> None:
    _graph(project, use_cache=True)
    lib = project / "lib.py"
    lib.write_text(
        lib.read_text().replace("raise NotImplementedError", "return 0"), encoding="utf-8"
    )
    edited = _graph(project, use_cache=True)
    assert ("run", "Disk.save") not in edited[1]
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
