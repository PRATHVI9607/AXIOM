"""Test selection from per-test coverage (`pytest --cov --cov-context=test`). Python only.

coverage.py does not say which code a data file was recorded on, so `axiom impact
--record-coverage -- <pytest command>` runs the tests itself and writes a sidecar (commit, data
hash, root) next to the data. Without a sidecar that matches both the data file and the commit
being compared with, coverage is not used.

The result is the union with the static selection: coverage only ADDS tests. It never removes one
and never lifts `run_all`, because a recording cannot show every dependency (values cached by an
earlier test or a session fixture, subprocesses, code imported before coverage started, another
test order).

No other language has a standard per-test coverage format, so their changes stay with the call
graph.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from axiom.services.ast_service import ParsedFunction, get_parser
from axiom.services.insights import files_with_tests

try:  # the `coverage` extra; imported here so a sandboxed thread never has to
    from coverage.numbits import numbits_to_nums
    from coverage.sqldata import SCHEMA
except ImportError:
    SCHEMA = ""

DATA_NAME = ".coverage"
SIDECAR_SUFFIX = "-axiom.json"  # not ".coverage.*": `coverage combine` would swallow that
MAX_DATA_BYTES = 64 * 1024 * 1024
MAX_SIDECAR_BYTES = 64 * 1024
MAX_LINE_HITS = 5_000_000  # (line, test) pairs held in memory
TOO_LARGE = "coverage file too large"
_PHASES = ("setup", "run", "teardown")
_PLAIN = re.compile(r"[\w.]+")  # a test or doctest name; ids reach command lines


class CoverageUnusable(Exception):
    """The coverage data cannot be trusted for this change; the message says why."""


@dataclass(frozen=True)
class Recorded:
    """Per-test coverage of one commit: root-relative file -> line -> contexts."""

    commit: str
    lines: dict[str, dict[int, list[str]]]
    tests: frozenset[str]  # pytest node ids, parameters removed


def sidecar_text(commit: str, data: bytes, root: str) -> str:
    """Contents of the sidecar that ties `data` to `commit`."""
    digest = hashlib.sha256(data).hexdigest()
    return json.dumps({"commit": commit, "sha256": digest, "root": root}) + "\n"


def _node_of(context: str) -> str | None:
    """`path::name[param]|run` -> `path::name`; None for anything pytest-cov did not write."""
    node, sep, phase = context.rpartition("|")
    if not sep or phase not in _PHASES or "::" not in node:
        return None
    return node.split("[", 1)[0]


def _plain_schema(db: sqlite3.Connection) -> dict[tuple[str, str], str]:
    """Every object of a database, its SQL without comments and layout."""
    rows = db.execute("select type, name, coalesce(sql, '') from sqlite_master")
    return {(t, n): " ".join(re.sub(r"--[^\n]*", "", sql).split()) for t, n, sql in rows}


def _check_schema(db: sqlite3.Connection) -> None:
    """Refuse a database that is not exactly coverage.py's: it may come from a tenant.

    A view, a trigger or a table without its unique constraints could make a query run for ever.
    """
    with closing(sqlite3.connect(":memory:")) as good:
        good.executescript(SCHEMA)
        if _plain_schema(db) != _plain_schema(good):
            raise CoverageUnusable("the data file does not have coverage.py's schema")


def _line_hits(db: sqlite3.Connection) -> dict[int, dict[int, set[str]]]:
    """file id -> line -> contexts, from line or branch data, bounded by MAX_LINE_HITS."""
    contexts = {i: str(name) for i, name in db.execute("select id, context from context")}
    found: dict[int, dict[int, set[str]]] = {}
    seen = 0

    def add(file: int, context: int, numbers: Iterable[int]) -> None:
        nonlocal seen
        lines = found.setdefault(file, {})
        name = contexts.get(context, "")
        seen += 1  # a row without lines still costs a step
        for n in numbers:
            if n > 0:  # arcs use negative numbers for entering and leaving code
                seen += 1
                lines.setdefault(n, set()).add(name)
        if seen > MAX_LINE_HITS:
            raise CoverageUnusable(TOO_LARGE)

    for file, context, blob in db.execute("select file_id, context_id, numbits from line_bits"):
        add(file, context, numbits_to_nums(blob))
    for file, context, a, b in db.execute("select file_id, context_id, fromno, tono from arc"):
        add(file, context, (a, b))
    return found


def load(data: bytes, sidecar: bytes) -> Recorded:
    """Read coverage bytes and their sidecar, in memory; CoverageUnusable if unsound.

    Nothing is written and no SQL taken from the data is run, so this works in the sandbox.
    """
    if not SCHEMA:
        raise CoverageUnusable(
            "the `coverage` package is not installed: pip install 'loki-axiom[coverage]'"
        )
    try:
        meta = json.loads(sidecar)
        commit, digest, root = (str(meta[k]) for k in ("commit", "sha256", "root"))
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise CoverageUnusable("the sidecar is not valid; record the coverage again") from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise CoverageUnusable("the data changed after it was recorded; record it again")
    prefix = root.rstrip("/\\").replace("\\", "/") + "/"
    lines: dict[str, dict[int, list[str]]] = {}
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(data)
            _check_schema(db)
            hits = _line_hits(db)
            for file, name in db.execute("select id, path from file"):
                path = name.replace("\\", "/")
                if Path(name).is_absolute():
                    if not path.startswith(prefix):
                        continue  # installed packages and other code outside the project
                    path = path.removeprefix(prefix)
                lines[path] = {n: sorted(c) for n, c in hits.get(file, {}).items()}
            tests = frozenset(
                node
                for (context,) in db.execute("select context from context")
                if (node := _node_of(context)) is not None
            )
    except (sqlite3.Error, ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise CoverageUnusable("the data file cannot be read") from exc
    if not tests:
        raise CoverageUnusable("no per-test contexts; run `pytest --cov --cov-context=test`")
    return Recorded(commit, lines, tests)


def _tests_in(contexts: Iterable[str]) -> set[str]:
    return {node for c in contexts if (node := _node_of(c)) is not None}


def _unrecorded(
    recorded: frozenset[str], tests: Mapping[str, list[ParsedFunction]], rel: Callable[[str], str]
) -> set[str]:
    """Test functions the recording never ran (new, skipped, deselected): nothing is known."""
    files = {n.split("::", 1)[0] for n in recorded}
    names = {n.rsplit("::", 1)[-1] for n in recorded}
    out: set[str] = set()
    for path, fns in tests.items():
        file = rel(path)
        name = PurePosixPath(file).name
        if file not in files and not any(fnmatch(name, g) for g in ("test_*.py", "*_test.py")):
            continue  # pytest would not collect it
        for f in fns:
            nested = any(
                o is not f and o.start_line < f.start_line and f.end_line <= o.end_line for o in fns
            )
            node = "::".join(p for p in (file, f.class_name, f.function_name) if p)
            # a method of a base class is recorded under the classes that inherit it
            inherited = (
                f.class_name and not f.class_name.startswith("Test") and f.function_name in names
            )
            if not (nested or inherited or node in recorded):
                out.add(node)
    return out


def select(
    result: dict[str, Any],
    recorded: Recorded,
    functions: list[ParsedFunction],
    changed: set[str],
    before: Mapping[str, str | None],
    *,
    root: str,
    is_test: Callable[[str], bool],
) -> dict[str, Any]:
    """The static `test_impact` result (paths relative to `root`) united with coverage evidence.

    Only `tests` grows; `unmapped` and `run_all` stay the static ones.

    `changed` is what `changed_ids` returned and `before` the old source of the changed files.
    Raises CoverageUnusable if the recorded test ids do not name files of this project.
    """
    prefix = root.rstrip("/") + "/"

    def rel(path: str) -> str:
        return path.removeprefix(prefix)

    by_id = {f.id: f for f in functions}
    now: dict[str, list[ParsedFunction]] = {}
    for f in functions:
        now.setdefault(rel(f.file_path), []).append(f)
    for node in recorded.tests:
        file = node.split("::", 1)[0]
        inside = not (PurePosixPath(file).is_absolute() or ".." in PurePosixPath(file).parts)
        known = file in now or file in before or (inside and (Path(root) / file).is_file())
        if not (inside and known):
            raise CoverageUnusable(
                "recorded test ids do not match the project: run pytest from the project root"
            )

    old_cache: dict[str, list[ParsedFunction]] = {}

    def old(file: str) -> list[ParsedFunction]:
        source = before.get(file)
        if file not in old_cache:
            old_cache[file] = (
                get_parser().parse_file(prefix + file, source) if source is not None else []
            )
        return old_cache[file]

    def counterparts(fn: ParsedFunction) -> list[ParsedFunction]:
        key = (fn.class_name, fn.function_name)
        return [o for o in old(rel(fn.file_path)) if (o.class_name, o.function_name) == key]

    hit: set[str] = set()
    for item in changed:
        fn = by_id.get(item)
        file = rel(fn.file_path if fn else item)
        covered = recorded.lines.get(file)
        if not covered:
            continue
        near: list[ParsedFunction] = []
        if fn is not None:  # a new function: whatever ran its class, else the file
            near = counterparts(fn) or [
                o for o in old(file) if fn.class_name and o.class_name == fn.class_name
            ]
        if near:
            hit |= _tests_in(c for o in near for n in range(o.start_line, o.end_line + 1)
                             for c in covered.get(n, ()))  # fmt: skip
        else:  # module-level change, removed function: anything that ran the file
            hit |= _tests_in(c for contexts in covered.values() for c in contexts)

    if changed:
        hit |= _unrecorded(recorded.tests, files_with_tests(functions, is_test), rel)

    tests = {t["node_id"]: {**t, "sources": ["static"]} for t in result["tests"]}
    defined = {f.function_name for f in functions}
    used_to = {f.function_name for file in before for f in old(file)}
    for node in sorted(hit):
        file, *names = node.split("::")
        if not all(_PLAIN.fullmatch(n) for n in names):
            continue
        name = names[-1]
        if node in tests:
            tests[node]["sources"].append("coverage")
            continue
        ids = {"::".join(p for p in (file, f.class_name, f.function_name) if p) for f in old(file)}
        here = [
            f
            for f in now.get(file, [])
            if "::".join(p for p in (file, f.class_name, f.function_name) if p) == node
        ]
        gone = node in ids or (name in used_to and name not in defined)
        if not (Path(root) / file).is_file() or (not here and gone):
            continue  # the test was removed or renamed: pytest could not run it
        tests[node] = {
            "function_id": here[0].id if here else node,
            "name": name,
            "file_path": file,
            "node_id": node,
            "sources": ["coverage"],
        }
    return {**result, "tests": [tests[n] for n in sorted(tests)]}


def apply(
    result: dict[str, Any],
    recorded: Recorded | str | None,
    commit: str | None,
    functions: list[ParsedFunction],
    changed: set[str],
    before: Mapping[str, str | None],
    *,
    root: str,
    is_test: Callable[[str], bool],
) -> dict[str, Any]:
    """`result` with `sources` per test and `coverage`: whether it was used, and if not why.

    `recorded` is the loaded data, the reason it could not be loaded, or None when not asked
    for; `commit` is the merge base the change is measured against.
    """
    reason = recorded if isinstance(recorded, str) else None
    if isinstance(recorded, Recorded):
        try:
            if recorded.commit != commit:
                raise CoverageUnusable(
                    f"recorded on commit {recorded.commit[:12]}, not on the merge base; "
                    "run the tests there and record again"
                )
            united = select(
                result, recorded, functions, changed, before, root=root, is_test=is_test
            )
            return {**united, "coverage": {"used": True, "reason": None}}
        except CoverageUnusable as exc:
            reason = str(exc)
    tests = [{**t, "sources": ["static"]} for t in result["tests"]]
    return {**result, "tests": tests, "coverage": {"used": False, "reason": reason}}
