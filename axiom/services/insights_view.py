"""Insights presentation: root-relative paths, end_line, capped clone sources (API + CLI)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from axiom.core.safe_open import ProjectDir
from axiom.services.ast_service import (
    EXT_TO_LANG,
    MAX_FILE_BYTES,
    ParsedFunction,
    code_lines,
    collect_source_files,
    get_parser,
)
from axiom.services.insights import files_with_tests, is_test_fn

MAX_SOURCE_CHARS = 4000
_PROSE_NAMES = ("README*", "CHANGELOG*", "LICENSE*", "CONTRIBUTING*")

LineRanges = list[tuple[int, int]] | None  # changed lines of one file; None = the whole file


def stripper(root: str | None) -> Callable[[str], str]:
    """Remove the project-root prefix from every path inside a string."""
    prefix = root.rstrip("/") + "/" if root else ""
    return (lambda s: s.replace(prefix, "")) if prefix else (lambda s: s)


def present_dead(
    dead: list[dict[str, Any]], functions: list[ParsedFunction]
) -> list[dict[str, Any]]:
    """Add `end_line` (from the parsed function) to each dead-code item."""
    end = {f.id: f.end_line for f in functions}
    return [{**d, "end_line": end.get(d["function_id"], d["line"])} for d in dead]


def present_cycles(
    cycles: list[dict[str, Any]], level: str, root: str | None
) -> list[dict[str, Any]]:
    """Relativise file paths in nodes, example_path, suggestion edges and hints (same strings)."""
    rel = stripper(root) if level == "file" else (lambda s: s)
    return [
        {
            **c,
            "nodes": [rel(n) for n in c["nodes"]],
            "example_path": [rel(n) for n in c["example_path"]],
            "break_suggestions": [
                {
                    **s,
                    "source": rel(s["source"]),
                    "target": rel(s["target"]),
                    "hint": rel(s["hint"]),
                }
                for s in c["break_suggestions"]
            ],
        }
        for c in cycles
    ]


def present_clones(
    groups: list[dict[str, Any]], functions: list[ParsedFunction], root: str | None
) -> list[dict[str, Any]]:
    """Add capped `source_text` to clone members and relativise their paths."""
    rel = stripper(root)
    src = {f.id: f.source_text for f in functions}
    return [
        {
            **g,
            "members": [
                {
                    **m,
                    "file_path": rel(m["file_path"]),
                    "source_text": (src.get(m["function_id"]) or "")[:MAX_SOURCE_CHARS],
                }
                for m in g["members"]
            ],
        }
        for g in groups
    ]


def present_paths(rows: list[dict[str, Any]], root: str | None, *keys: str) -> list[dict[str, Any]]:
    """Relativise the given string keys of each row."""
    rel = stripper(root)
    return [{**r, **{k: rel(r[k]) for k in keys if k in r}} for r in rows]


def present_impact(res: dict[str, Any], root: str | None) -> dict[str, Any]:
    """Relativise test paths/node ids in a test_impact result."""
    rel = stripper(root)
    tests = [
        {**t, "file_path": rel(t["file_path"]), "node_id": rel(t["node_id"])} for t in res["tests"]
    ]
    return {**res, "tests": tests}


# decorators that only wrap the function they sit on: nothing else learns of it
_INERT = frozenset(
    [
        "property",
        "staticmethod",
        "classmethod",
        "functools.cache",
        "functools.lru_cache",
        "functools.cached_property",
        "abc.abstractmethod",
        "typing.final",
    ]
)


def _inert(decorator: str, f: ParsedFunction) -> bool:
    """True for a Python decorator that registers nothing."""
    head, _, rest = decorator.removeprefix("@").split("(")[0].strip().partition(".")
    if head == f.function_name and rest in ("setter", "deleter"):
        return True
    return ".".join(filter(None, (f.imports.get(head, head), rest))) in _INERT


def _module_code(
    path: str, source: str, functions: list[ParsedFunction], skip: frozenset[int] = frozenset()
) -> list[str] | None:
    """The code lines of `source` outside every function, less those in `skip`; None if it
    cannot be parsed."""
    lines = code_lines(path, source)
    if lines is None:
        return None
    return [
        text
        for n, text in lines.items()
        if n not in skip and not any(f.start_line <= n <= f.end_line for f in functions)
    ]


def _may_be_imported(path: str, root: str) -> bool:
    """True if another source file may use `path`'s module-level names.

    Naming the module anywhere counts. Go shares a package's names without any import.
    """
    this = Path(path)
    if this.suffix == ".go":
        return True
    name = this.parent.name if this.stem in ("__init__", "index", "mod") else this.stem
    word = re.compile(rf"\b{re.escape(name)}\b")
    try:
        with ProjectDir(root) as project:
            return any(
                word.search(project.read_text(other, MAX_FILE_BYTES))
                for other in collect_source_files(root)
                if Path(other).resolve() != this.resolve()
            )
    except OSError:
        return True


def _changed_beyond_functions(
    old: str,
    now: list[ParsedFunction],
    own_tests: bool,
    is_test: Callable[[str], bool],
    root: str,
) -> bool:
    """True if the edit since `old` is not accounted for by the functions the file has now.

    That is: a function vanished (deleted or renamed, so its callers' tests are unknown), or
    code outside every function differs. The latter is covered by a file's own tests only when
    no other file imports it.
    """
    path = now[0].file_path
    before = get_parser().parse_file(path, old)
    ids = {f.id for f in now}
    if any(f.id not in ids and not (own_tests and is_test_fn(f, is_test)) for f in before):
        return True
    try:
        with ProjectDir(root) as project:
            new = project.read_text(path, MAX_FILE_BYTES)
    except OSError:
        return True
    # a new function's inert decorator is part of that function, not a module-level change
    old_ids = {f.id for f in before}
    own_lines = frozenset(
        n
        for f in now
        if f.language == "python"
        and f.id not in old_ids
        and all(_inert(d, f) for d in f.decorators)
        for n in range(f.decorator_line or f.start_line, f.start_line)
    )
    module = _module_code(path, old, before)
    if module is not None and module == _module_code(path, new, now, own_lines):
        return False
    return not own_tests or _may_be_imported(path, root)


_PYTEST_CONFIGS = ("pytest.ini", ".pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml")
# `--doctest-glob=x`, `--doctest-glob x`, and the quoted and TOML list forms of both
_DOCTEST_GLOB = re.compile(r"""--doctest-glob(?:=|[\\"',\s]+)[\\"']*([^\\"',\s\]]+)""")


def _doctest_globs(root: str) -> set[str]:
    """Patterns of the text files pytest runs as doctests; `test*.txt` it always does."""
    globs = {"test*.txt"}
    for name in _PYTEST_CONFIGS:
        try:
            with ProjectDir(root) as project:
                text = project.read_text(name, MAX_FILE_BYTES)
        except OSError:
            continue
        globs.update(_DOCTEST_GLOB.findall(text))
    return globs


def _is_documentation(path: PurePosixPath, doctests: set[str]) -> bool:
    """README, CHANGELOG, LICENSE, CONTRIBUTING and the top-level docs/ tree. Nothing else,
    and none of those that pytest runs (`doctests`, matched the way pytest matches them).

    Other text files (VERSION.txt, fixtures, prompts) can be read by tests, and neither source
    code nor dependency lists are prose wherever they sit.
    """
    suffix = path.suffix.lower()
    if suffix in EXT_TO_LANG or any(
        fnmatch(path.name, g) for g in ("requirements*", "constraints*")
    ):
        return False
    if any(fnmatch(f"/{path}", f"*/{g}") if "/" in g else fnmatch(path.name, g) for g in doctests):
        return False
    if [d for d in path.parts[:-1] if d != ".."][:1] == ["docs"]:  # ".." = above the root
        return True
    return suffix in {"", ".md", ".rst", ".txt"} and any(
        fnmatch(path.name, g) for g in _PROSE_NAMES
    )


def changed_ids(
    functions: list[ParsedFunction],
    changes: Mapping[str, LineRanges],
    ids: set[str],
    root: str,
    *,
    is_test: Callable[[str], bool],
    base: Mapping[str, str | None] | None = None,
) -> set[str]:
    """What `test_impact` should treat as changed: function ids plus explicitly given `ids`.

    A source file counts the functions its line ranges overlap (all of them for test files and
    whole-file changes). `base` maps changed source files to their old content (None = too large
    to read). A file's own relative path is added, and so reported as unmapped (run everything),
    when the functions cannot tell which tests matter: a function vanished or module-level code
    changed since `base`, a source file with no functions (deleted ones included), conftest.py,
    and any other file but documentation. Line ranges or test-support files without `base` count
    as such too.
    """
    rel = stripper(root)
    by_file: dict[str, list[ParsedFunction]] = defaultdict(list)
    for f in functions:
        by_file[rel(f.file_path)].append(f)
    tested = {rel(p) for p in files_with_tests(functions, is_test)}
    out = set(ids)
    doctests = _doctest_globs(root)
    for name, ranges in changes.items():
        path = rel(name).removeprefix("./")
        pure = PurePosixPath(path)
        if _is_documentation(pure, doctests):
            continue
        in_file = by_file.get(path, [])
        if pure.suffix.lower() not in EXT_TO_LANG or pure.name == "conftest.py" or not in_file:
            out.add(path)
            continue
        if not ranges or is_test(path):  # no line information = the whole file
            out |= {f.id for f in in_file}
        else:
            out |= {
                f.id
                for f in in_file
                if any(f.start_line <= hi and lo <= f.end_line for lo, hi in ranges)
            }
        old = (base or {}).get(path)
        if old is not None:
            unknown = _changed_beyond_functions(old, in_file, path in tested, is_test, root)
        elif path in (base or {}):  # existed, but too large to compare
            unknown = True
        else:  # nothing to compare with
            unknown = bool(ranges) or (is_test(path) and path not in tested)
        if unknown:
            out.add(path)
    return out
