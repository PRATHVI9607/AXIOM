# FactStore: indexes, per-file replacement, dedup and dict round trip.
from __future__ import annotations

import json

from axiom.facts.model import Fact
from axiom.facts.store import FactStore


def _f(kind: str, subject: str, obj: str, file: str) -> Fact:
    return Fact(kind, subject, obj, provider="p", provider_version="1", file=file)


def _store() -> FactStore:
    s = FactStore()
    s.add(
        [
            _f("defines", "a.py", "fa", "a.py"),
            _f("defines", "b.py", "fb", "b.py"),
            _f("defines", "b.py", "leaf", "b.py"),
            _f("calls", "fa", "fb", "a.py"),
            _f("refs", "fa", "leaf", "a.py"),
            _f("calls", "fb", "fa", "b.py"),
        ]
    )
    return s


def test_outgoing_and_incoming_by_kind() -> None:
    s = _store()
    assert [f.object for f in s.outgoing("fa")] == ["fb", "leaf"]
    assert [f.object for f in s.outgoing("fa", "refs")] == ["leaf"]
    assert [f.subject for f in s.incoming("fa", "calls")] == ["fb"]
    assert len(s.by_kind("defines")) == 3
    assert s.outgoing("nobody") == [] and s.by_kind("spec") == []


def test_replace_file_drops_only_that_file() -> None:
    s = _store()
    s.replace_file("a.py", [_f("defines", "a.py", "fa2", "a.py")])
    assert s.files() == {"a.py", "b.py"}
    assert [f.object for f in s.by_kind("defines")] == ["fb", "leaf", "fa2"]
    assert s.outgoing("fa") == [] and s.incoming("fb", "calls") == []


def test_replace_file_drops_edges_into_its_functions() -> None:
    s = _store()
    s.replace_file("b.py", [])
    assert s.outgoing("fa") == []  # including `leaf`, which is nobody's subject
    assert len(s) == 1 and s.files() == {"a.py"}
    s.add([_f("calls", "fa", "fb", "a.py")])
    assert [f.subject for f in s.incoming("fb")] == ["fa"]


def test_version_bumps() -> None:
    s = FactStore()
    s.add([])
    s.replace_file("a.py", [_f("defines", "a.py", "fa", "a.py")])
    assert s.version == 2


def test_duplicate_adds_are_ignored() -> None:
    s = _store()
    s.add([_f("calls", "fa", "fb", "a.py")])
    assert len(s) == 6 and len(s.outgoing("fa", "calls")) == 1


def test_round_trip_keeps_len_and_queries() -> None:
    s = _store()
    s.skipped = 2
    t = FactStore.from_dict(json.loads(json.dumps(s.to_dict())))
    assert (len(t), t.version, t.skipped, t.files()) == (len(s), s.version, 2, s.files())
    assert t.outgoing("fa") == s.outgoing("fa") and t.incoming("fa") == s.incoming("fa")


def test_unusual_paths_round_trip() -> None:
    paths = ["pkg/módulo ü.py", "C:\\src\\a b.py", "./a.py"]
    s = FactStore()
    s.add([_f("defines", p, f"f{i}", p) for i, p in enumerate(paths)])
    t = FactStore.from_dict(json.loads(json.dumps(s.to_dict())))
    assert t.files() == set(paths)
    t.replace_file(paths[1], [])
    assert t.files() == {paths[0], paths[2]}


def test_replace_file_keeps_other_files_imports() -> None:
    s = FactStore()
    s.add([_f("imports", "a.py", "os", "a.py"), _f("imports", "b.py", "os", "b.py")])
    s.replace_file("a.py", [])
    assert [f.subject for f in s.by_kind("imports")] == ["b.py"]
