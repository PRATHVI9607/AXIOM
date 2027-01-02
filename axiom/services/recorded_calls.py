"""Calls seen while the project's own tests ran (`axiom record`), as evidence for the blast radius.

The recording is `.axiom/calls.json` in the project root. It adds callers that the source does not
show, and it rules out a listed caller that shared MIN_SHARED tests with the target without ever
being above it on the stack. Functions are matched by path, name and body, so code edited since the
recording is never ruled out, nor is anything that reaches the target through edited code.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import subprocess
import tempfile
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from axiom.core.safe_open import read_beneath
from axiom.services.ast_service import ParsedFunction
from axiom.services.gnn_service import IntentGraph

logger = logging.getLogger(__name__)

NAME = ".axiom/calls.json"
VERSION = 2
MAX_BYTES = 32 * 1024 * 1024
MIN_SHARED = 3  # chosen on the development projects of eval/blast
PLUGIN = "axiom_calls"


@dataclass(frozen=True)
class Observed:
    """A recording matched to the functions of one graph, by function id."""

    digest: str
    callers: dict[str, set[str]] = field(default_factory=dict)  # function -> who called it
    above: dict[str, set[str]] = field(default_factory=dict)  # function -> who was on the stack
    tests: dict[str, frozenset[int]] = field(default_factory=dict)
    current: frozenset[str] = frozenset()  # functions whose body is the recorded one
    cut: frozenset[str] = frozenset()  # functions that also ran on a stack that led to no test

    def rules_out(self, caller: str, target: str) -> bool:
        """Whether the tests ran both often enough to have shown `caller` above `target`."""
        if target in self.cut or caller in self.above.get(target, ()):
            return False
        here, there = self.tests.get(caller), self.tests.get(target)
        return bool(here and there) and len(here & there) >= MIN_SHARED  # type: ignore[operator]


def _keys(functions: Iterable[ParsedFunction], root: str) -> dict[tuple[str, str, int], Any]:
    """(path below the root, qualified name, how many before it have that name) -> function."""
    out: dict[tuple[str, str, int], Any] = {}
    seen: dict[tuple[str, str], int] = defaultdict(int)
    prefix = root.rstrip(os.sep) + os.sep
    for f in functions:
        if f.language == "python" and f.file_path.startswith(prefix):
            name = f.file_path[len(prefix) :].replace(os.sep, "/"), f.qualified_name
            out[(*name, seen[name])] = f
            seen[name] += 1
    return out


def finder(functions: Sequence[ParsedFunction], root: str) -> Callable[[str], int | None]:
    """Maps a plugin's "<path>:<line>" to the index of the innermost function holding the line.

    A lambda belongs to the function around it.
    """
    at: dict[str, list[tuple[int, int, int]]] = defaultdict(list)
    for i, f in enumerate(functions):
        path = os.path.relpath(f.file_path, root).replace(os.sep, "/")
        at[path].append((f.decorator_line or f.start_line, f.end_line, i))
    for rows in at.values():
        rows.sort()

    def find(name: str) -> int | None:
        path, _, text = name.rpartition(":")
        line, rows = int(text), at.get(path.replace(os.sep, "/"), [])
        for start, end, i in reversed(rows[: bisect_right(rows, line, key=lambda r: r[0])]):
            if start <= line <= end:
                return i
        return None

    return find


def merge(raws: Iterable[dict[str, Any]], functions: list[ParsedFunction], root: str) -> str:
    """The recording as text, from the plugin's files (one per test process)."""
    keys = list(_keys(functions, root).items())
    find = finder([f for _, f in keys], root)
    tests: dict[int, set[int]] = defaultdict(set)
    pairs: dict[str, dict[int, set[int]]] = {
        "callers": defaultdict(set),
        "above": defaultdict(set),
    }
    cut: set[int] = set()
    total = 0
    for raw in raws:
        ids = [find(name) for name, _, _ in raw["functions"]]
        for at_i, (_, ran, whole) in zip(ids, raw["functions"], strict=True):
            if at_i is not None:
                tests[at_i].update(total + n for n in ran)
                if not whole:
                    cut.add(at_i)
        for kind, found in pairs.items():
            for up, i in raw[kind]:
                caller, callee = ids[up], ids[i]
                if caller is not None and callee is not None and caller != callee:
                    found[callee].add(caller)
        total += raw["tests"] + 1
    lines = [
        [
            *key,
            f.content_hash,
            sorted(tests[i]) if i in tests else [],
            *(sorted(p[i]) if i in p else [] for p in pairs.values()),
            i not in cut,
        ]
        for i, (key, f) in enumerate(keys)
    ]
    return json.dumps({"version": VERSION, "functions": lines}, separators=(",", ":")) + "\n"


def match(data: bytes, functions: list[ParsedFunction], root: str) -> Observed:
    """`data` for these functions. ValueError if it is not a recording of this version."""
    digest = hashlib.sha256(data).hexdigest()
    try:
        raw = json.loads(data)
        if raw["version"] != VERSION:
            raise ValueError("made by another version of AXIOM, run `axiom record` again")
        here = _keys(functions, root)
        ids: list[str | None] = []
        out = Observed(digest)
        current, cut = set(), set()
        for path, name, nth, body, tests, _, _, whole in raw["functions"]:
            f = here.get((path, name, nth))
            ids.append(f.id if f else None)
            if f and whole is not True:
                cut.add(f.id)
            if f and f.content_hash == body:
                current.add(f.id)
                out.tests[f.id] = frozenset(int(t) for t in tests)
        for i, row in zip(ids, raw["functions"], strict=True):
            if i is None:
                continue
            for into, found in ((out.callers, row[5]), (out.above, row[6])):
                if ups := {up for n in found if (up := ids[_index(n)]) is not None}:
                    into[i] = ups
    except (LookupError, TypeError, ArithmeticError, AttributeError, RecursionError) as exc:
        raise ValueError("not a recording of `axiom record`") from exc
    return Observed(digest, out.callers, out.above, out.tests, frozenset(current), frozenset(cut))


def _index(n: Any) -> int:
    if type(n) is not int or n < 0:
        raise TypeError("not an index")
    return n


def attach(graph: IntentGraph, functions: list[ParsedFunction], root: str) -> None:
    """Give `graph` the project's recording, if there is a usable one. Reads only inside `root`."""
    try:
        data = read_beneath(root, NAME, MAX_BYTES)
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTDIR):
            logger.warning("%s not used: %s", NAME, exc.strerror)
        graph.observed = None
        return
    held = graph.observed
    if held is not None and held.digest == hashlib.sha256(data).hexdigest():
        return
    try:
        graph.observed = match(data, functions, root)
    except ValueError as exc:
        logger.warning("%s not used: %s", NAME, exc)
        graph.observed = None


def run(root: Path, command: Sequence[str]) -> list[dict[str, Any]]:
    """Run the pytest `command` in `root` with the plugin. RuntimeError if it recorded nothing."""
    with tempfile.TemporaryDirectory() as tmp:
        folder = str(Path(__file__).resolve().parents[1] / "recorder")
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(filter(None, [folder, os.environ.get("PYTHONPATH")])),
            "PYTEST_ADDOPTS": f"-p {PLUGIN} {os.environ.get('PYTEST_ADDOPTS', '')}".strip(),
            "AXIOM_CALLS_ROOT": str(root),
            "AXIOM_CALLS_OUT": str(Path(tmp) / "calls"),
        }
        try:
            done = subprocess.run(list(command), cwd=root, env=env, check=False)
        except OSError as exc:
            raise RuntimeError(f"cannot run {command[0]}: {exc}") from exc
        if done.returncode not in (0, 1):  # 1: some tests failed, the calls are still real
            raise RuntimeError(f"the test command exited with {done.returncode}")
        raws = [json.loads(p.read_text("utf-8")) for p in sorted(Path(tmp).iterdir())]
    if not any(raw["functions"] for raw in raws):
        raise RuntimeError("the command ran no project function under pytest")
    return raws
