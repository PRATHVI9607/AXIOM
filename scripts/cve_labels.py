# PrimeVul-style clean labels for fix commits: which functions a fix really changed.
"""A function counts as *changed* when the fix deleted or changed one of its lines and the edit is
more than comments, layout, a move or a consistent rename. Pure insertions do not count. A fix is
*single-function* when exactly one function was touched at all and it counts as changed.

Import ``clean_labels`` (hunks come from ``build_cve_dataset.parse_diff``).
"""

from __future__ import annotations

import keyword
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent)]

from build_cve_dataset import Hunks, label_functions  # noqa: E402

from axiom.services.ast_service import ParsedFunction  # noqa: E402
from axiom.services.gnn_service import mask_source  # noqa: E402

_TOKEN = re.compile(r"\w+|[^\w\s]")
_KEYWORDS = frozenset(keyword.kwlist) | frozenset(
    "break case catch class const continue default delete do else enum export extends false "  # noqa: SIM905
    "finally for function if import in instanceof let new null of return super switch this throw "
    "true try typeof undefined var void while with yield async await static".split()
)

Files = Mapping[str, Sequence[ParsedFunction]]  # path -> functions of that file


class Labels(NamedTuple):
    """Labels of one fix, keyed by pre-fix function id."""

    touched: set[str]  # noisy: any removed, changed or surrounding line
    changed: dict[str, ParsedFunction | None]  # clean: its post-fix version, None if not found
    single: bool


def tokens(fn: ParsedFunction) -> tuple[str, ...]:
    """The function's tokens with comments and layout removed."""
    return tuple(_TOKEN.findall(mask_source(fn.source_text, fn.language)[1]))


def is_rename(old: tuple[str, ...], new: tuple[str, ...]) -> bool:
    """True when ``new`` only renames variables of ``old``.

    Every differing identifier must map one-to-one, appear at least twice, vanish from the other
    side and never be a keyword, a call target or an attribute, so ``eval`` -> ``int`` is a change.
    """
    if len(old) != len(new) or old == new:
        return False
    forward: dict[str, str] = {}
    for a, b in zip(old, new, strict=True):
        if a != b and forward.setdefault(a, b) != b:
            return False
    if len(set(forward.values())) != len(forward):
        return False
    for a, b in forward.items():
        if not (a.isidentifier() and b.isidentifier()) or {a, b} & _KEYWORDS:
            return False
        if a in new or b in old or old.count(a) < 2:
            return False
        for i, token in enumerate(old):
            if token == a and (old[i + 1 : i + 2] == ("(",) or old[max(i - 1, 0) : i] == (".",)):
                return False
    return all(forward.get(a, a) == b for a, b in zip(old, new, strict=True))


def _by_name(files: Files) -> dict[tuple[str, str, int], ParsedFunction]:
    """(path, qualified name, occurrence) -> function."""
    out: dict[tuple[str, str, int], ParsedFunction] = {}
    seen: Counter[tuple[str, str]] = Counter()
    for path, fns in files.items():
        for fn in sorted(fns, key=lambda f: f.start_line):
            key = (path, fn.qualified_name)
            out[(*key, seen[key])] = fn
            seen[key] += 1
    return out


def clean_labels(pre: Files, post: Files, hunks: Hunks) -> Labels:
    """Labels from the parsed files before and after a fix, and the old-side diff hunks.

    ``pre`` and ``post`` must hold every file the fix touches; more files are fine.
    """
    touched: set[str] = set()
    edited: set[str] = set()
    for path, ranges in hunks.items():
        fns = list(pre.get(path, ()))
        spans = [(f.start_line, f.end_line) for f in fns]
        touched |= {fns[i].id for i in label_functions(spans, ranges)}
        removed = [(start, count) for start, count in ranges if count]
        edited |= {fns[i].id for i in label_functions(spans, removed)}

    pre_named, post_named = _by_name(pre), _by_name(post)
    pre_bodies = Counter(tokens(f) for fns in pre.values() for f in fns)
    post_bodies = Counter(tokens(f) for fns in post.values() for f in fns)
    changed: dict[str, ParsedFunction | None] = {}
    for key, fn in pre_named.items():
        if fn.id not in edited:
            continue
        body = tokens(fn)
        if post_bodies[body] >= pre_bodies[body]:  # comments or layout only, or moved unchanged
            continue
        after = post_named.get(key)
        if after is not None and is_rename(body, tokens(after)):
            continue
        changed[fn.id] = after
    return Labels(touched, changed, len(touched) == 1 and set(changed) == touched)
