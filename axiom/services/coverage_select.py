"""Test selection from per-test coverage (`pytest --cov --cov-context=test`). Python only.

coverage.py does not say which code a data file was recorded on, so `axiom impact
--record-coverage` writes a sidecar (commit, data hash, root) next to it. Without a sidecar that
matches both the data file and the commit being compared with, coverage is not used.

The result is the union with the static selection. Coverage adds tests, and it lifts `run_all`
only for a changed function that recorded test calls executed and import time did not. It cannot
see code run in a subprocess, or a value computed once and cached for later tests.

No other language has a standard per-test coverage format, so their changes stay with the call
graph.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from axiom.services.ast_service import ParsedFunction, get_parser
from axiom.services.insights import files_with_tests

DATA_NAME = ".coverage"
SIDECAR_SUFFIX = "-axiom.json"  # not ".coverage.*": `coverage combine` would swallow that
MAX_DATA_BYTES = 64 * 1024 * 1024
MAX_SIDECAR_BYTES = 64 * 1024
MAX_LINE_HITS = 5_000_000  # (line, test) pairs held in memory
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


def _check_data(path: Path) -> None:
    """Refuse a database that is not exactly coverage.py's: it may come from a tenant.

    A view or a table without its unique constraints could make coverage's queries run for ever,
    and a few large blobs could expand to any amount of memory.
    """
    from coverage import CoverageData

    ours = path.with_name("schema")
    CoverageData(basename=str(ours)).add_lines({"x": [1]})
    with closing(sqlite3.connect(ours)) as good, closing(sqlite3.connect(path)) as db:
        if _plain_schema(db) != _plain_schema(good):
            raise CoverageUnusable("the data file does not have coverage.py's schema")
        hits = db.execute("select count(*) from arc").fetchone()[0]
        for (blob,) in db.execute("select numbits from line_bits"):
            hits += int.from_bytes(blob, "little").bit_count()
            if hits > MAX_LINE_HITS:
                break
    if hits > MAX_LINE_HITS:
        raise CoverageUnusable("the data file is too large")


def load(data: bytes, sidecar: bytes) -> Recorded:
    """Read coverage bytes and their sidecar from a private copy; CoverageUnusable if unsound."""
    try:
        from coverage import CoverageData
        from coverage.exceptions import CoverageException
    except ImportError as exc:
        raise CoverageUnusable("the `coverage` package is not installed") from exc
    try:
        meta = json.loads(sidecar)
        commit, digest, root = (str(meta[k]) for k in ("commit", "sha256", "root"))
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise CoverageUnusable("the sidecar is not valid; record the coverage again") from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise CoverageUnusable("the data changed after it was recorded; record it again")
    prefix = root.rstrip("/\\").replace("\\", "/") + "/"
    lines: dict[str, dict[int, list[str]]] = {}
    with tempfile.TemporaryDirectory(prefix="axiom-cov-") as tmp:
        copy = Path(tmp) / "data"
        copy.write_bytes(data)
        try:
            _check_data(copy)
            stored = CoverageData(basename=str(copy))
            stored.read()
            contexts = stored.measured_contexts()
            for name in stored.measured_files():
                path = name.replace("\\", "/")
                if Path(name).is_absolute():
                    if not path.startswith(prefix):
                        continue  # installed packages and other code outside the project
                    path = path.removeprefix(prefix)
                lines[path] = stored.contexts_by_lineno(name)
            tests = frozenset(n for c in contexts if (n := _node_of(c)) is not None)
        except (CoverageException, sqlite3.Error, ValueError, TypeError, AttributeError) as exc:
            raise CoverageUnusable("the data file cannot be read") from exc
    if not tests:
        raise CoverageUnusable("no per-test contexts; run `pytest --cov --cov-context=test`")
    return Recorded(commit, lines, tests)


_HEADER = ("def ", "async def ", "class ", "@")


def _body_contexts(
    covered: Mapping[int, list[str]], functions: Iterable[ParsedFunction]
) -> set[str]:
    """Contexts that executed the bodies of `functions` (headers also run at import)."""
    out: set[str] = set()
    for fn in functions:
        source = fn.source_text.split("\n")
        for n in range(fn.start_line, fn.end_line + 1):
            i = n - fn.start_line
            if i < len(source) and not source[i].lstrip().startswith(_HEADER):
                out.update(covered.get(n, ()))
    return out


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

    unmapped: list[str] = []
    for item in result["unmapped"]:
        fn = by_id.get(item)
        contexts = (
            _body_contexts(recorded.lines.get(rel(fn.file_path), {}), counterparts(fn))
            if fn is not None and fn.language == "python"
            else set()
        )
        # "" is import time: then any test may depend on it. Set-up only can be a shared fixture.
        if "" in contexts or not any(c.endswith("|run") for c in contexts):
            unmapped.append(item)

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
    return {
        **result,
        "tests": [tests[n] for n in sorted(tests)],
        "unmapped": unmapped,
        "run_all": bool(unmapped),
    }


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
