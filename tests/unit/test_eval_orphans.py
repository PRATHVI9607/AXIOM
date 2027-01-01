# Unit tests of the orphan benchmark: what it moves, what it may choose, how it counts.
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import eval_orphans as eo  # noqa: E402

SOURCE = '''import functools


class A:
    @functools.cache
    def _f(self, n):
        """Doc."""
        return self._f(n - 1) if n else 0

    def go(self):
        return self._f(2), self._f(1)
'''


def test_an_orphan_keeps_its_recursion_and_loses_every_use() -> None:
    defs = eo.definitions("a.py", ast.parse(SOURCE))
    target = next(d for d in defs if d.name == "_f")
    uses = [("a.py", 8, 20), ("a.py", 11, 20), ("a.py", 11, 32)]
    (text,) = eo.orphan({"a.py": SOURCE}, {target: uses}).values()
    ns: dict[str, type] = {}
    exec(text, ns)  # noqa: S102 - the source above
    assert ns["A"]().go() == (0, 0)
    original, copy = (ast.unparse(f) for f in ast.parse(text).body[1].body[:2])  # type: ignore[attr-defined]
    assert "self._f(" in original and "_moved" not in original
    assert copy.count("_f_moved(") == 2 and "@functools.cache" in copy
    assert "self._f_moved(2), self._f_moved(1)" in text


def test_probes_tell_the_copy_from_the_original() -> None:
    target = next(d for d in eo.definitions("a.py", ast.parse(SOURCE)) if d.name == "_f")
    (text,) = eo.orphan({"a.py": SOURCE}, {target: [("a.py", 11, 20)]}, "hit('{}')").values()
    hits: list[str] = []
    ns: dict[str, type] = {"hit": hits.append}  # type: ignore[dict-item]
    exec(text, ns)  # noqa: S102 - the source above
    ns["A"]().go()
    assert hits[0] == "0m" and "0" in hits  # the missed use runs the original: not an orphan


def test_only_functions_that_can_be_judged_are_eligible() -> None:
    source = (
        "@route\ndef _a():\n    return 1\ndef _b():\n    return 1\ndef c():\n    return 1\n"
        "def _idle():\n    return 1\ndef __d__():\n    return 1\ndef _e(): return 1\n"
        "def _f():\n    @deco\n    def g():\n        return 1\n    return g\n"
    )
    defs = eo.definitions("m.py", ast.parse(source))
    ran = {"m.py": set(range(1, 30)) - {9}}
    assert [d.name for d in eo.eligible(defs, ran, library=True)] == ["_b", "_f"]
    assert [d.name for d in eo.eligible(defs, ran, library=False)] == ["_b", "c", "_f"]
    assert next(d for d in defs if d.name == "_f").body == 14  # the decorator, not the def


def test_recall_adds_up_the_bands() -> None:
    labels = [{"repo": "r", "band": b, "vulture": v} for b, v in
              (("high", True), ("medium", False), ("low", True), (None, True))]  # fmt: skip
    alarms = {"high": [], "medium": [], "low": ["x"], "vulture": ["x", "y"]}
    got = eo.summarise({"r": {"labels": labels, "live": 10, "false_alarms": alarms}})
    assert [got["recall"][k]["k"] for k in ("high", "medium", "low", "vulture")] == [1, 2, 3, 3]
    assert got["live_called_dead"]["vulture"]["value"] == 0.2
