"""Insights presentation: root-relative paths, end_line, capped clone sources (API + CLI)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from axiom.services.ast_service import ParsedFunction

MAX_SOURCE_CHARS = 4000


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


def changed_ids(
    functions: list[ParsedFunction], files: set[str], ids: set[str], root: str | None
) -> set[str]:
    """Function ids in the changed files (matched root-relative) plus explicitly given ids."""
    rel = stripper(root)
    want = {rel(f).removeprefix("./") for f in files}
    return {f.id for f in functions if rel(f.file_path) in want} | ids
