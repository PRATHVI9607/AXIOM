"""Declarative summaries of library higher-order functions (data for value_flow.py)."""

from __future__ import annotations

from typing import NamedTuple


class Summary(NamedTuple):
    """The callable a library function runs: its position, its keyword, and what it gets:
    `rest` (the arguments after it), `args` (the `args=` tuple) or `each` (the elements of the
    other arguments)."""

    at: int | None
    kw: str | None
    gets: str = ""


# Keys are the dotted name as the imports resolve it; `.name` matches a method of any object.
CALLS: dict[str, Summary] = {
    "threading.Thread": Summary(None, "target", "args"),
    "multiprocessing.Process": Summary(None, "target", "args"),
    "threading.Timer": Summary(1, "function", "args"),
    ".submit": Summary(0, None, "rest"),
    ".map": Summary(0, None, "each"),
    "map": Summary(0, None, "each"),
    "filter": Summary(0, None, "each"),
    "sorted": Summary(None, "key", "each"),
    "min": Summary(None, "key", "each"),
    "max": Summary(None, "key", "each"),
    ".sort": Summary(None, "key", ""),
    "functools.reduce": Summary(0, None, "each"),
    "atexit.register": Summary(0, None, "rest"),
    "signal.signal": Summary(1, None, ""),
    ".call_soon": Summary(0, None, "rest"),
    ".call_soon_threadsafe": Summary(0, None, "rest"),
    ".call_later": Summary(1, None, "rest"),
    ".call_at": Summary(1, None, "rest"),
    ".run_in_executor": Summary(1, None, "rest"),
    ".add_done_callback": Summary(0, None, ""),
    "asyncio.to_thread": Summary(0, None, "rest"),
    "fastapi.Depends": Summary(0, "dependency", ""),
    "django.urls.path": Summary(1, "view", ""),
    "django.urls.re_path": Summary(1, "view", ""),
}
# `partial(f, a)` is `f` with `a` bound.
PARTIAL = frozenset({"functools.partial", "functools.partialmethod"})
# These hand back their first argument (a decorator registry keeps the name it decorates).
IDENTITY = frozenset(
    {
        "property", "classmethod", "staticmethod", "functools.wraps", "functools.lru_cache",
        "functools.cache", "functools.cached_property", "contextlib.contextmanager",
        "contextlib.asynccontextmanager", "typing.cast",
    }
)  # fmt: skip
# Methods that put their argument in the container, and that take elements out of it.
STORES = frozenset({"append", "appendleft", "add", "insert", "setdefault", "extend", "update"})
LOADS = frozenset({"get", "pop", "popleft", "popitem", "values", "items", "copy", "setdefault"})
# Builtins whose result holds the elements of their arguments.
ELEMENTS = frozenset({"list", "tuple", "set", "dict", "iter", "reversed", "sorted", "enumerate",
                      "zip", "next", "frozenset"})  # fmt: skip
