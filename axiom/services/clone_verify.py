"""Semantic clones, retrieve then verify: name-bag candidates, tree-sitter structural check.

Not wired into the product yet: precision on real code awaits hand labels (eval/clones/).
"""

from __future__ import annotations

import math
import re
import textwrap
import zlib
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from axiom.services.ast_service import ASTParser

FEATURES = ("tokens", "lcs", "tree", "stmts")
# a clone needs both; printed by `scripts/eval_semantic_clones.py bcb-tune` (BigCloneBench dev half)
MIN_LCS = 0.65
MIN_TREE = 0.75
OVERLAP = 0.3  # SourcererCC-style: share of the larger bag a candidate must cover
MAX_POSTINGS = 1000  # a name in more functions than this cannot single out a candidate
# shorter functions look alike by accident: never candidates
MIN_LINES = 5
MIN_TOKENS = 40

_PARSER = ASTParser()
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_STATEMENT = ("_statement", "_declaration", "_clause", "assignment")


@dataclass(frozen=True)
class Profile:
    """What is compared of one function."""

    stream: tuple[str, ...]  # leaf tokens, identifiers and literals abstracted
    tokens: Counter[str]
    tree: Counter[tuple[str, ...]]  # pq-grams of node types (approximates tree edit distance)
    stmts: Counter[int]  # hashes of abstracted statement subtrees
    bag: Counter[str]  # identifier words and literals: what candidates are found by
    lines: int


def profile(source: str, language: str) -> Profile:
    """Parse one function's source. Blocking, CPU only."""
    data = textwrap.dedent(source).encode()
    root = _PARSER._parser_for(language).parse(data).root_node
    stream: list[str] = []
    tree: Counter[tuple[str, ...]] = Counter()
    stmts: Counter[int] = Counter()
    bag: Counter[str] = Counter()

    def walk(node: Any, parent: str) -> int:
        kind = node.type
        if kind.endswith("comment"):
            return 0
        children = node.children
        if not children or ("string" in kind and "template" not in kind):
            text = (node.text or b"").decode(errors="replace")
            if kind.endswith("identifier"):
                leaf = "ID"
                bag.update(w.lower() for w in _WORD.findall(text))
            elif any(k in kind for k in ("literal", "string", "integer", "float", "number")):
                leaf = "LIT"
                bag[text] += 1
            else:
                leaf = kind
            stream.append(leaf)
            return zlib.crc32(leaf.encode())
        padded = ["*", "*", *(c.type for c in children if c.is_named), "*", "*"]
        for i in range(len(padded) - 2):
            tree[(parent, kind, *padded[i : i + 3])] += 1
        h = zlib.crc32(kind.encode())
        for child in children:
            h = zlib.crc32(walk(child, kind).to_bytes(4, "little"), h)
        if kind.endswith(_STATEMENT):
            stmts[h] += 1
        return h

    try:
        walk(root, "*")
    except RecursionError:  # pathological nesting: compare what was collected
        pass
    lines = len(source.strip().splitlines())
    return Profile(tuple(stream), Counter(stream), tree, stmts, bag, lines)


def _dice(a: Counter[Any], b: Counter[Any]) -> float:
    total = a.total() + b.total()
    if not total:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return 2 * sum(min(n, b[k]) for k, n in a.items() if k in b) / total


def _lcs_ratio(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    """2*LCS/(|a|+|b|), bit-parallel (Hyyro): one big-int step per token of ``b``."""
    if not a or not b:
        return 0.0
    masks: dict[str, int] = {}
    for i, t in enumerate(a):
        masks[t] = masks.get(t, 0) | 1 << i
    full = (1 << len(a)) - 1
    v = full
    for t in b:
        u = v & masks.get(t, 0)
        v = ((v + u) | (v - u)) & full
    return 2 * (len(a) - v.bit_count()) / (len(a) + len(b))


def similarity(a: Profile, b: Profile) -> tuple[float, ...]:
    """The :data:`FEATURES` of a pair, each in [0, 1]."""
    return (
        _dice(a.tokens, b.tokens),
        _lcs_ratio(a.stream, b.stream),
        _dice(a.tree, b.tree),
        _dice(a.stmts, b.stmts),
    )


def is_clone(a: Profile, b: Profile) -> bool:
    """The verifier: syntax tree and token order both agree (cheaper test first)."""
    return _dice(a.tree, b.tree) >= MIN_TREE and _lcs_ratio(a.stream, b.stream) >= MIN_LCS


def candidates(profiles: Sequence[Profile]) -> set[tuple[int, int]]:
    """Index pairs worth verifying: large enough, and sharing names or statements."""
    keep = [
        i for i, p in enumerate(profiles) if p.lines >= MIN_LINES and len(p.stream) >= MIN_TOKENS
    ]
    found = overlapping([profiles[i].bag for i in keep])
    found |= overlapping([profiles[i].stmts for i in keep])
    return {(keep[i], keep[j]) for i, j in found}


def overlapping(bags: Sequence[Counter[Any]]) -> set[tuple[int, int]]:
    """Index pairs ``(i, j)``, i < j, whose bags share :data:`OVERLAP` of the larger one.

    Each bag is indexed under its rarest names only (prefix filtering): two bags that
    overlap enough must share one of them.
    """
    seen: Counter[str] = Counter()
    for b in bags:
        seen.update(b.keys())
    index: defaultdict[Any, list[int]] = defaultdict(list)
    out: set[tuple[int, int]] = set()
    sizes = [b.total() for b in bags]
    for i in sorted(range(len(bags)), key=sizes.__getitem__):  # earlier bags are never larger
        size = sizes[i]
        left = size - math.ceil(OVERLAP * size) + 1
        near: set[int] = set()
        for name in sorted(bags[i], key=lambda n: (seen[n], n)):
            if left <= 0:
                break
            left -= bags[i][name]
            if seen[name] <= MAX_POSTINGS:
                near.update(index[name])
                index[name].append(i)
        for j in near:
            if sizes[j] >= OVERLAP * size:
                shared = sum(min(n, bags[j][k]) for k, n in bags[i].items() if k in bags[j])
                if shared >= OVERLAP * size:
                    out.add((min(i, j), max(i, j)))
    return out
