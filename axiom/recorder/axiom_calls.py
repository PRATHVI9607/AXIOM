"""pytest plugin of `axiom record`: which functions each test ran, and what was above them.

It runs inside the project's own Python, so it imports nothing but pytest and the standard library.
Functions are named "<path>:<first line>", the first line being that of the first decorator.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Iterable, Iterator
from types import CodeType, FrameType
from typing import Any

import pytest

ROOT = os.path.realpath(os.environ.get("AXIOM_CALLS_ROOT", ".")) + os.sep
OUT = os.environ.get("AXIOM_CALLS_OUT", "")
OWNER = "axiom-calls"
MON: Any = getattr(sys, "monitoring", None)  # Python 3.12+

# code objects are known by id: hashing one reads all of its bytecode. `kept` keeps the ids valid.
names: dict[int, str] = {}
kept: list[CodeType] = []
ran: dict[int, list[int]] = {}  # function -> numbers of the tests that ran it
suite: set[int] = set()  # code of the tests: what is above it says nothing about the product
stacks: set[tuple[int, ...]] = set()  # a function, then the project functions above it
cut: set[int] = set()  # functions that ran, at least once, on a stack that leads to no test
MAIN = threading.main_thread().ident or 0
count = 0
recording = False
tool: int | None = None


def name_of(code: CodeType) -> str:
    """ "<path>:<first line>", or "" for code outside the project and for module bodies."""
    name = names.get(id(code))
    if name is None:
        path = os.path.realpath(code.co_filename)
        inside = path.startswith(ROOT) and code.co_name != "<module>"
        name = names[id(code)] = f"{path[len(ROOT):]}:{code.co_firstlineno}" if inside else ""
        kept.append(code)
        if inside and is_test(name):
            suite.add(id(code))
    return name


def is_test(name: str) -> bool:
    """Whether the named function belongs to the test suite."""
    *folders, file = name.rpartition(":")[0].split(os.sep)
    return bool({"test", "tests"} & set(folders)) or file.startswith(("test_", "conftest"))


def climb(frame: FrameType | None, stack: list[int]) -> bool:
    """Add the project functions from `frame` up to the test to `stack`; False without a test."""
    while frame is not None:
        up = frame.f_code
        if name_of(up):
            stack.append(id(up))
            if id(up) in suite:
                return True
        frame = frame.f_back
    return False


def on_start(code: CodeType, _offset: int) -> Any:
    """A function starts, or a generator goes on: note the project functions on the stack."""
    if not name_of(code):
        return MON.DISABLE
    if not recording:
        return None
    tests = ran.setdefault(id(code), [])
    if not tests or tests[-1] != count:
        tests.append(count)
    stack = [id(code)]
    whole = climb(sys._getframe(1).f_back, stack)
    if not whole and threading.get_ident() != MAIN:
        # another thread does the work of a caller that waits for it, as a test client's loop does
        waiting: list[int] = []
        whole = climb(sys._current_frames().get(MAIN), waiting)
        stack += waiting if whole else []
    if not whole:
        cut.add(id(code))
    stacks.add(tuple(stack))  # frames are not kept: that would keep the program's objects alive
    return None


def pytest_configure() -> None:
    """Start listening, unless this is a pytest that a recorded test started in its process."""
    global tool
    if not OUT:
        return
    if MON is None:
        raise pytest.UsageError("axiom record needs the project to run on Python 3.12 or newer")
    if any(MON.get_tool(i) == OWNER for i in range(6)):
        return
    free = [i for i in (4, 3) if MON.get_tool(i) is None]
    if not free:
        raise pytest.UsageError("axiom record: another tool is using sys.monitoring")
    tool = free[0]
    MON.use_tool_id(tool, OWNER)
    for event in (MON.events.PY_START, MON.events.PY_RESUME):
        MON.register_callback(tool, event, on_start)
    MON.set_events(tool, MON.events.PY_START | MON.events.PY_RESUME)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol() -> Iterator[None]:
    """Record only while a test and its fixtures run, never while files are imported."""
    global count, recording
    outer = recording
    if not outer:
        count += 1
    recording = tool is not None
    try:
        return (yield)
    finally:
        recording = outer


def pytest_unconfigure() -> None:
    """Write what was seen; each process (pytest-xdist workers too) writes a file of its own."""
    global tool
    if tool is None or recording:
        return
    MON.set_events(tool, 0)
    MON.free_tool_id(tool)
    tool = None
    callers = {stack[1::-1] for stack in stacks if len(stack) > 1}
    above = {(up, stack[0]) for stack in stacks for up in stack[1:]}
    number = {code: i for i, code in enumerate(ran)}

    def pairs(found: Iterable[tuple[int, ...]]) -> list[list[int]]:
        for up, _ in found:
            number.setdefault(up, len(number))
        return [[number[a], number[b]] for a, b in found]

    data = {"tests": count, "callers": pairs(callers), "above": pairs(above)}
    data["functions"] = [[names[code], ran.get(code, []), code not in cut] for code in number]
    with open(f"{OUT}.{os.getpid()}", "w", encoding="utf-8") as fh:
        json.dump(data, fh)
