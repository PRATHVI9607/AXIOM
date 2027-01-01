"""Test selection from per-test coverage (`pytest --cov --cov-context=test`). Python only.

coverage.py does not say which code a data file was recorded on, so `axiom impact
--record-coverage -- <pytest command>` runs the tests itself and writes a sidecar (commit, data
hash, root) next to the data. Without a sidecar that matches both the data file and the commit
being compared with, coverage is not used.

The result is the union with the static selection: coverage only ADDS tests, and `run_all` when
changed code ran outside every test. It never removes a test and never lifts `run_all`, because a
recording cannot show every dependency (values cached by an earlier test or a session fixture,
subprocesses, code imported before coverage started, another test order).

`fast` is the exception the user has to ask for: it narrows the selection to what the recording
ran plus the direct callers, and may lift `run_all`, so it can miss tests (see `FAST_NOTE`).

No other language has a standard per-test coverage format, so their changes stay with the call
graph.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
import sys
import threading
from array import array
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from axiom.core.safe_open import ProjectDir
from axiom.services.ast_service import MAX_FILE_BYTES, ParsedFunction, get_parser
from axiom.services.insights import files_with_tests

try:  # the `coverage` extra; imported here so a sandboxed thread never has to
    from coverage.sqldata import SCHEMA
except ImportError:
    SCHEMA = ""

DATA_NAME = ".coverage"
SIDECAR_SUFFIX = "-axiom.json"  # not ".coverage.*": `coverage combine` would swallow that
MAX_DATA_BYTES = 64 * 1024 * 1024
MAX_SIDECAR_BYTES = 64 * 1024
# what a data file may expand to; a tenant controls it, so each is checked before the work
MAX_LINE_HITS = 5_000_000  # rows plus (line, test) pairs
MAX_LINES = 1_000_000  # distinct (file, line): each costs a few hundred bytes
MAX_NAMES = 200_000  # test contexts, and files
_SET_BYTE = re.compile(rb"[^\x00]")
FAST_NOTE = (
    "fast mode can miss affected tests. On 41 held-out commits, honouring run_all, it missed none "
    "(95% lower bound: 91% of commits fully caught; safe mode also none). Running only the listed "
    "tests: mean recall 0.96, worst commit 0.00. Blind spots: state cached across tests, session "
    "and module fixtures, subprocesses, test order, names looked up at run time."
)
FAST_NEEDS_RECORDING = "fast mode needs a coverage recording"
TOO_LARGE = "coverage file too large"
BUSY = "coverage busy"
# a loaded file can take a few hundred MiB, and requests run in parallel
LOAD_WAIT_SECONDS = 2.0
_SLOTS = threading.BoundedSemaphore(2)
_PHASES = ("setup", "run", "teardown")
_PLAIN = re.compile(r"[\w.]+")  # a test or doctest name; ids reach command lines


class CoverageUnusable(Exception):
    """The coverage data cannot be trusted for this change; the message says why."""


@contextmanager
def slot() -> Iterator[bool]:
    """Hold one of the two places for loaded coverage data; False if none came free in time.

    Keep it until the loaded data is dropped, so that it bounds memory and not only parsing.
    """
    free = _SLOTS.acquire(timeout=LOAD_WAIT_SECONDS)
    try:
        yield free
    finally:
        if free:
            _SLOTS.release()


@dataclass(frozen=True)
class Recorded:
    """Per-test coverage of one commit: root-relative file -> line -> indexes into `contexts`."""

    commit: str
    lines: dict[str, dict[int, array[int]]]  # an index may repeat
    tests: frozenset[str]  # pytest node ids, parameters removed
    contexts: list[str] = field(default_factory=list)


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


def _names(db: sqlite3.Connection, query: str) -> dict[int, str]:
    """id -> name rows of a `context` or `file` table, at most MAX_NAMES of them."""
    rows = db.execute(f"{query} limit {MAX_NAMES + 1}").fetchall()
    if len(rows) > MAX_NAMES:
        raise CoverageUnusable(TOO_LARGE)
    if not all(isinstance(name, str) for _, name in rows):
        raise CoverageUnusable("the data file cannot be read")
    return dict(rows)


def _set_bits(blob: bytes) -> Iterator[int]:
    """The numbers in a coverage.py `numbits` blob; runs of zero bytes cost next to nothing."""
    for found in _SET_BYTE.finditer(blob):
        at = found.start()
        yield from (at * 8 + bit for bit in range(8) if blob[at] >> bit & 1)


def _line_hits(
    db: sqlite3.Connection, index: Mapping[int, int]
) -> dict[int, dict[int, array[int]]]:
    """file id -> line -> context indexes, from line or branch data, within the limits above.

    `index` maps the database's context ids to positions in `Recorded.contexts`. Arrays, not
    sets of names: a set per line costs several times as much.
    """
    found: dict[int, dict[int, array[int]]] = {}
    hits = distinct = 0

    def add(file: int, context: int, count: int, numbers: Iterable[int]) -> None:
        nonlocal hits, distinct
        hits += 1 + count  # a row without lines still costs a step
        if hits > MAX_LINE_HITS:  # before `numbers` is expanded
            raise CoverageUnusable(TOO_LARGE)
        lines = found.setdefault(file, {})
        at = index.get(context)
        for n in numbers:
            if n > 0 and at is not None:  # arcs use negative numbers to enter and leave code
                held = lines.get(n)
                if held is None:
                    distinct += 1
                    if distinct > MAX_LINES:
                        raise CoverageUnusable(TOO_LARGE)
                    lines[n] = array("I", (at,))
                elif held[-1] != at:
                    held.append(at)

    for file, context, blob in db.execute("select file_id, context_id, numbits from line_bits"):
        add(file, context, int.from_bytes(blob, "little").bit_count(), _set_bits(blob))
    for file, context, a, b in db.execute("select file_id, context_id, fromno, tono from arc"):
        add(file, context, 2, (a, b))
    return found


def _open(db: sqlite3.Connection, data: bytes) -> None:
    """Load `data` into `db` as untrusted: coverage.py's schema, and a structure that checks out."""
    if sys.version_info >= (3, 12):
        db.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
    db.execute("PRAGMA trusted_schema=OFF")
    db.deserialize(data)
    # first: quick_check would evaluate a CHECK constraint that a foreign schema brought along
    _check_schema(db)
    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise CoverageUnusable("the data file is damaged")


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
    lines: dict[str, dict[int, array[int]]] = {}
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            _open(db, data)
            named = _names(db, "select id, context from context")
            contexts = list(named.values())
            hits = _line_hits(db, {key: at for at, key in enumerate(named)})
            for file, name in _names(db, "select id, path from file").items():
                path = name.replace("\\", "/")
                if Path(name).is_absolute():
                    if not path.startswith(prefix):
                        continue  # installed packages and other code outside the project
                    path = path.removeprefix(prefix)
                lines[path] = hits.get(file, {})
            tests = frozenset(n for c in contexts if (n := _node_of(c)) is not None)
    except (sqlite3.Error, ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise CoverageUnusable("the data file cannot be read") from exc
    if not tests:
        raise CoverageUnusable("no per-test contexts; run `pytest --cov --cov-context=test`")
    return Recorded(commit, lines, tests, contexts)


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

    `tests` grows, and `run_all` is set when changed code ran at import or collection; `unmapped`
    stays the static one.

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
    at_import = ""  # a changed file some of whose changed code ran outside every test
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
            spans = [n for o in near for n in range(o.start_line, o.end_line + 1)]
            ran = {at for n in spans for at in covered.get(n, ())}
            # the `def` line runs at import; only a one-liner has its body there
            body = [n for o in near for n in range(o.start_line + 1, o.end_line + 1)]
            called = {at for n in (body or spans) for at in covered.get(n, ())}
        else:  # module-level change, removed function: anything that ran the file
            ran = called = {at for held in covered.values() for at in held}
        hit |= _tests_in(recorded.contexts[at] for at in ran)
        # a brand-new function has no old span, so no old code of it can have run anywhere
        if (near or fn is None) and any(_node_of(recorded.contexts[at]) is None for at in called):
            at_import = at_import or file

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
    out = {**result, "tests": [tests[n] for n in sorted(tests)]}
    if at_import:  # whoever imports or collects it depends on it: no list of tests is enough
        out["run_all"] = True
        out["reason"] = f"changed code runs at import/collection ({at_import})"
    return out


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


def _defined(source: str) -> set[str]:
    """Names a module defines or imports, methods included."""
    out: set[str] = set()
    todo: list[ast.AST] = [ast.parse(source)]
    while todo:
        for node in ast.iter_child_nodes(todo.pop()):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                out.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                out.add(node.id)
            elif isinstance(node, ast.alias):
                out.add(node.asname or node.name.split(".")[0])
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                todo.append(node)
    return out


def _collection_names(source: str) -> set[str]:
    """Names used while a module is imported: outside every function body."""
    out: set[str] = set()
    todo: list[ast.AST] = [ast.parse(source)]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            todo.extend((*node.decorator_list, node.args))
            continue
        if isinstance(node, ast.Name):
            out.add(node.id)
        elif isinstance(node, ast.Attribute):
            out.add(node.attr)
        elif isinstance(node, ast.alias):
            out.add(node.name.split(".")[-1])
        todo.extend(ast.iter_child_nodes(node))
    return out


def _broken_collection(
    functions: list[ParsedFunction],
    before: Mapping[str, str | None],
    root: str,
    is_test: Callable[[str], bool],
) -> Iterator[ParsedFunction]:
    """Tests of files that no longer collect: at import they name something the change removed
    or renamed (a `conftest.py` doing so takes every test below it)."""
    gone: set[str] = set()
    try:
        project = ProjectDir(root)
    except OSError:
        return  # an unreadable root already forces run_all
    with project:
        for file, old in before.items():
            if old is None or not file.endswith((".py", ".pyi")):
                continue
            try:
                new = project.read_text(file, MAX_FILE_BYTES)
            except FileNotFoundError:
                new = ""
            except OSError:
                continue  # a file that cannot be read already forces run_all
            try:
                gone |= _defined(old) - _defined(new)
            except (SyntaxError, ValueError):
                continue  # nor one that cannot be parsed
        if not gone:
            return
        tests = files_with_tests(functions, is_test)
        conftests = {f.file_path for f in functions if Path(f.file_path).name == "conftest.py"}
        names: dict[str, set[str]] = {}
        for path in {*tests, *conftests}:
            try:
                names[path] = _collection_names(project.read_text(path, MAX_FILE_BYTES))
            except (OSError, SyntaxError, ValueError):
                continue
    for path_, used in names.items():
        if not gone & used:
            continue
        if Path(path_).name == "conftest.py":
            below = str(Path(path_).parent) + "/"
            yield from (f for p, fns in tests.items() if p.startswith(below) for f in fns)
        else:
            yield from tests[path_]


def fast(
    direct: dict[str, Any],
    recorded: Recorded | str | None,
    commit: str | None,
    functions: list[ParsedFunction],
    changed: set[str],
    before: Mapping[str, str | None],
    *,
    root: str,
    is_test: Callable[[str], bool],
) -> dict[str, Any] | str:
    """`direct` (the changed tests and direct callers) united with the recorded tests that ran the
    change, or why fast mode cannot be used (the caller then selects the safe way).

    `run_all` is kept only for changes the recording cannot speak about: other languages and files
    no recorded test ran.
    """
    prefix = root.rstrip("/") + "/"
    have = {t["function_id"] for t in direct["tests"]}
    extra = []
    for f in _broken_collection(functions, before, root, is_test):
        if f.id not in have:
            file = f.file_path.removeprefix(prefix)
            node = "::".join(p for p in (file, f.class_name, f.function_name) if p)
            entry = {"function_id": f.id, "name": f.function_name}
            extra.append({**entry, "file_path": file, "node_id": node})
    direct = {**direct, "tests": [*direct["tests"], *extra]}
    result = apply(direct, recorded, commit, functions, changed, before, root=root, is_test=is_test)
    if not result["coverage"]["used"]:
        why = result["coverage"]["reason"]
        return f"{FAST_NEEDS_RECORDING} ({why})" if why else FAST_NEEDS_RECORDING
    assert isinstance(recorded, Recorded)
    paths = {f.id: f.file_path for f in functions}
    for item in sorted(changed):
        file = paths.get(item, item).removeprefix(prefix)
        if not file.endswith((".py", ".pyi")) or file not in recorded.lines:
            result["run_all"], result["reason"] = True, f"no recorded test ran {file}"
            break
    return result
