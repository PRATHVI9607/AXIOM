"""pytest plugin of `axiom break`: one function raises while the tests run.

It runs inside the project's own Python, on a copy of the project. Nothing is edited there either:
the failure is raised in memory. Without AXIOM_BREAK=1 it only notes which tests run the function.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Iterator
from types import CodeType
from typing import Any

import pytest
from axiom_calls import MAIN, MON, climb, name_of, names, suite  # type: ignore[import-not-found]

COPY = os.path.realpath(os.environ["AXIOM_CALLS_ROOT"])
ORIGINAL = os.environ["AXIOM_BREAK_ORIGINAL"]
OUT = os.environ["AXIOM_BREAK_OUT"]
with open(os.environ["AXIOM_BREAK_PLAN"], encoding="utf-8") as _fh:
    PLAN = json.load(_fh)
TARGET: str = PLAN["target"]
BREAKS: bool = PLAN["break"]
ONLY: set[str] = set(PLAN["tests"])
TRIED: set[str] = set(PLAN["tried"])

hits: set[str] = set()  # tests that ran the function
failed: set[str] = set()  # tests that failed
broke: set[str] = set()  # functions that the failure left
tried: set[str] = set()  # functions above the target when it failed
thrown: set[int] = set()  # generators the failure was thrown into, and not left yet
test = ""  # the running test
failing = False  # the target has started to fail in this test
in_tests = False  # the failure has already passed through test code
tool: int | None = None


class InjectedFault(Exception):
    """What the broken function raises."""


def in_copy(path: str) -> str:
    """The copy's own file for a path of the original project, or the path as it is."""
    real = os.path.realpath(path)
    if real != ORIGINAL and not real.startswith(ORIGINAL + os.sep):
        return path
    mine = COPY + real[len(ORIGINAL) :]
    return mine if os.path.exists(mine) else path  # a virtual environment is not copied


def redirect() -> None:
    """An editable install points at the original: import the copy instead."""
    sys.path[:] = [in_copy(p) if p else p for p in sys.path]
    for finder in sys.meta_path:
        home = sys.modules.get(getattr(finder, "__module__", ""))
        mapping = getattr(home, "MAPPING", None)  # setuptools' editable finder
        if isinstance(mapping, dict):
            mapping.update({k: in_copy(v) for k, v in mapping.items() if isinstance(v, str)})


redirect()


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


def on_start(code: CodeType, _offset: int) -> Any:
    """The target starts: fail, if a caller is waiting that has not had its turn."""
    global failing, in_tests
    if name_of(code) != TARGET:
        return MON.DISABLE
    if not test:
        return None
    hits.add(test)
    if not BREAKS:
        return None
    stack: list[int] = []
    if not climb(sys._getframe(1).f_back, stack) and threading.get_ident() != MAIN:
        waiting: list[int] = []
        if climb(sys._current_frames().get(MAIN), waiting):
            stack += waiting
    above = {names[i] for i in stack if i not in suite}
    if TRIED and not failing and above <= TRIED:
        return None
    failing = True
    in_tests = False
    tried.update(above)
    raise InjectedFault(f"axiom break: {TARGET}")


def on_throw(code: CodeType, _offset: int, exc: BaseException) -> None:
    """A `with` block that fails throws into its generator: that one did not call the block."""
    if test and name_of(code) and caused(exc):
        thrown.add(id(code))


def on_unwind(code: CodeType, _offset: int, exc: BaseException) -> None:
    """A function that the failure leaves broke, if product code alone links it to the target."""
    global in_tests
    if not test or not (name := name_of(code)) or not caused(exc):
        return
    if id(code) in thrown:
        thrown.discard(id(code))
    elif id(code) in suite:
        in_tests = True
    elif not in_tests and name != TARGET:
        broke.add(name)


def pytest_configure(config: pytest.Config) -> None:
    """Start listening; a project's `-x` would end the run at the first broken test."""
    global tool
    config.option.maxfail = 0
    config.option.tbstyle = "line"  # nobody reads these tracebacks, and long ones take most time
    tool = next((i for i in (4, 3) if MON.get_tool(i) is None), None)
    if tool is None:
        raise pytest.UsageError("axiom break: another tool is using sys.monitoring")
    MON.use_tool_id(tool, "axiom-break")
    MON.register_callback(tool, MON.events.PY_START, on_start)
    events = MON.events.PY_START
    if BREAKS:
        MON.register_callback(tool, MON.events.PY_UNWIND, on_unwind)
        MON.register_callback(tool, MON.events.PY_THROW, on_throw)
        events |= MON.events.PY_UNWIND | MON.events.PY_THROW
    MON.set_events(tool, events)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Once it is known which tests run the function, run only those."""
    if ONLY:
        config.hook.pytest_deselected(items=[i for i in items if i.nodeid not in ONLY])
        items[:] = [i for i in items if i.nodeid in ONLY]


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item: pytest.Item) -> Iterator[None]:
    """Break the function only while a test and its fixtures run."""
    global failing, in_tests, test
    outer, test = test, test or item.nodeid
    if not outer:
        failing = in_tests = False
    try:
        return (yield)
    finally:
        test = outer


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if report.failed:
        failed.add(report.nodeid)


def pytest_sessionfinish() -> None:
    """Write what was seen; pytest-xdist workers write a file each."""
    files = [getattr(m, "__file__", None) or "" for m in list(sys.modules.values())]
    data = {
        "hits": sorted(hits),
        "failed": sorted(failed),
        "broke": sorted(broke),
        "tried": sorted(tried),
        # modules of the original project: the copy was not what the tests ran
        "strayed": sorted(f for f in files if f and in_copy(f) != f),
    }
    with open(f"{OUT}.{os.getpid()}", "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def pytest_unconfigure() -> None:
    """Stop listening: the callbacks must not run while the interpreter shuts down."""
    global tool
    if tool is not None:
        MON.set_events(tool, 0)
        MON.free_tool_id(tool)
        tool = None
