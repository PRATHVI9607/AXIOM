"""pytest plugin: record which in-repo functions really call which (ground truth).

    TRACE_ROOT=<repo> TRACE_OUT=<file.json> python -m pytest -p trace_calls  (with scripts/ on
    PYTHONPATH)

`calls` come from the CALL event (site -> callee); `direct` pairs a function with whatever starts
directly under its frame, which also catches properties and decorators.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
from typing import Any

ROOT = os.path.realpath(os.environ.get("TRACE_ROOT", ".")) + os.sep
MON = sys.monitoring
TOOL = MON.PROFILER_ID
calls: dict[tuple[str, int, str, int], set[tuple[str, int, str]]] = {}
direct: set[tuple[str, int, str, str, int, str]] = set()
_lines: dict[Any, list[int | None]] = {}


def _code_of(obj: Any) -> Any:
    if isinstance(obj, type):
        obj = obj.__dict__.get("__init__") or getattr(obj, "__init__", None)
    obj = getattr(obj, "__func__", obj)
    try:
        obj = inspect.unwrap(obj)
    except Exception:  # hostile __getattr__ on a traced object
        return None
    code = getattr(obj, "__code__", None)
    if code is None and not inspect.isbuiltin(obj):
        code = getattr(getattr(type(obj), "__call__", None), "__code__", None)  # noqa: B004
    return code


def _rel(filename: str) -> str:
    return filename[len(ROOT) :] if filename.startswith(ROOT) else ""


def _on_call(code: Any, offset: int, obj: Any, arg0: Any) -> Any:
    caller = _rel(code.co_filename)
    if not caller:
        return MON.DISABLE
    lines = _lines.get(code)
    if lines is None:
        lines = _lines[code] = [p[0] for p in code.co_positions()]
    target = _code_of(obj)
    line = lines[offset // 2]
    if line is None or target is None or not (callee := _rel(target.co_filename)):
        return None
    key = (caller, code.co_firstlineno, code.co_name, line)
    calls.setdefault(key, set()).add((callee, target.co_firstlineno, target.co_name))
    return None


def _on_start(code: Any, offset: int) -> Any:
    callee = _rel(code.co_filename)
    if not callee:
        return MON.DISABLE
    up = sys._getframe(1).f_back
    if up is not None and (caller := _rel(up.f_code.co_filename)):
        c = up.f_code
        direct.add((caller, up.f_lineno, c.co_name, callee, code.co_firstlineno, code.co_name))
    return None


def pytest_configure(config: Any) -> None:
    MON.use_tool_id(TOOL, "axiom-trace")
    MON.register_callback(TOOL, MON.events.CALL, _on_call)
    MON.register_callback(TOOL, MON.events.PY_START, _on_start)
    MON.set_events(TOOL, MON.events.CALL | MON.events.PY_START)


def pytest_unconfigure(config: Any) -> None:
    MON.set_events(TOOL, 0)
    with open(os.environ["TRACE_OUT"], "w", encoding="utf-8") as fh:
        json.dump(
            {"calls": [[list(k), sorted(v)] for k, v in calls.items()], "direct": sorted(direct)},
            fh,
        )
