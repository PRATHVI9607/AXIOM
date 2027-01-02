"""pytest plugin for scripts/eval_blast.py: records what each test runs, or breaks one function.

Uses sys.monitoring (Python 3.12+), so the code under test is not edited. Functions are named
"<path>:<first line>", the first line being that of the first decorator, as in a code object.
"""

from __future__ import annotations

import json
import os
import sys
from types import CodeType

import pytest

ROOT = os.path.realpath(os.environ["BLAST_ROOT"]) + os.sep
OUT = os.environ["BLAST_OUT"]
TARGET = os.environ.get("BLAST_TARGET", "")
TRIED = frozenset(json.loads(os.environ.get("BLAST_TRIED", "[]")))  # by earlier rounds
MON = sys.monitoring
TOOL = 4
EV = MON.events

runs: dict[str, set[str]] = {}  # test -> functions it ran
broke: set[str] = set()  # functions the injected failure left
via: set[tuple[str, int, str, str]] = set()  # caller, line, library between, function it came from
last = ""  # the project function the current failure left last
hits = 0
tried: set[str] = set()  # project functions above the target when it failed
failing = False  # the target has started to fail in this test
now: set[str] | None = None  # what the current test ran; None = between tests
names: dict[CodeType, str] = {}
thrown: set[CodeType] = set()  # generators a failure was thrown into, and not left yet
in_tests = False  # the current failure has already passed through test code


class InjectedFault(Exception):
    """What the broken function raises."""


def name_of(code: CodeType) -> str:
    """ "<path>:<first line>", or "" for code outside the project."""
    if code not in names:
        path = os.path.realpath(code.co_filename)
        inside = path.startswith(ROOT) and not code.co_filename.startswith("<")
        names[code] = f"{path[len(ROOT):]}:{code.co_firstlineno}" if inside else ""
    return names[code]


def caused(exc: BaseException | None) -> bool:
    """True if the injected failure is `exc` or one it was raised from or while handling."""
    seen: set[int] = set()
    todo = [exc]
    while todo:
        e = todo.pop()
        if e is None or id(e) in seen:
            continue
        if isinstance(e, InjectedFault):
            return True
        seen.add(id(e))
        todo += [e.__cause__, e.__context__]
    return False


def waiting() -> set[str]:
    """Project functions above the target now, up to the test that called them."""
    found: set[str] = set()
    frame = sys._getframe(2).f_back  # this function, the callback, the target
    while frame is not None:
        name = name_of(frame.f_code)
        if name and is_test(name):
            break
        if name:
            found.add(name)
        frame = frame.f_back
    return found


def on_start(code: CodeType, _offset: int) -> object:
    global failing, hits, in_tests, last
    name = name_of(code)
    if now is None or not name:
        return MON.DISABLE if not name else None
    if TARGET:
        if name == TARGET:
            above = waiting()
            if TRIED and not failing and above <= TRIED:
                return None  # works until a caller that no earlier round tried needs it
            failing = True
            tried.update(above)
            hits += 1
            in_tests = False
            last = name
            raise InjectedFault(name)
        return MON.DISABLE
    now.add(name)
    return MON.DISABLE  # once per test: events are restarted for the next one


def is_test(name: str) -> bool:
    """True for a function of the test suite."""
    *folders, file = name.rpartition(":")[0].split("/")
    return bool({"test", "tests"} & set(folders)) or file.startswith(("test_", "conftest"))


def on_throw(code: CodeType, _offset: int, exc: BaseException) -> None:
    """A `with` block that fails throws into its generator: that one did not call the block."""
    if now is not None and name_of(code) and caused(exc):
        thrown.add(code)


def on_unwind(code: CodeType, _offset: int, exc: BaseException) -> None:
    """A function that the failure leaves broke, if product code alone links it to the target."""
    global in_tests, last
    if now is None or not (name := name_of(code)) or not caused(exc):
        return
    if code in thrown:
        thrown.discard(code)
    elif is_test(name):
        in_tests = True
    elif not in_tests:
        broke.add(name)
        tb = exc.__traceback__
        below = tb.tb_next if tb else None
        lib = below.tb_frame.f_code if below else None
        between = f"{lib.co_filename}:{lib.co_name}" if lib and not name_of(lib) else ""
        via.add((name, tb.tb_lineno if tb else 0, between, last))
        last = name


def pytest_configure() -> None:
    MON.use_tool_id(TOOL, "axiom-blast")
    MON.register_callback(TOOL, EV.PY_START, on_start)
    MON.set_events(TOOL, EV.PY_START | ((EV.PY_UNWIND | EV.PY_THROW) if TARGET else 0))
    if TARGET:
        MON.register_callback(TOOL, EV.PY_UNWIND, on_unwind)
        MON.register_callback(TOOL, EV.PY_THROW, on_throw)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item):  # type: ignore[no-untyped-def]
    """Record or break only while a test (with its fixtures) runs, never during collection."""
    global failing, now
    MON.restart_events()
    failing = False
    now = set()
    try:
        return (yield)
    finally:
        if not TARGET:
            # a node id is relative to pytest's root directory, which need not be ours
            path = os.path.relpath(os.path.realpath(item.path), ROOT)
            runs[f"{path}::{item.nodeid.partition('::')[2]}"] = now
        now = None


def pytest_sessionfinish() -> None:
    MON.set_events(TOOL, 0)
    data = (
        {"hits": hits, "broke": sorted(broke), "via": sorted(via), "tried": sorted(tried)}
        if TARGET
        else {k: sorted(v) for k, v in runs.items()}
    )
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
