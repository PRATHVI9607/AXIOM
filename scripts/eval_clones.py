# Precision and recall of clone detection against an independent tokenizer and jscpd.
"""The oracle enumerates functions with `ast` and tokenizes them with the standard library's
`tokenize`; AXIOM's tree-sitter parser and tokenizer are not used to judge themselves.

Two functions are clones when their normalised token sequences are identical (type 1/2) or their
5-token shingle sets have Jaccard >= 0.85. Recall is measured over *all* pairs of each repo, and
separately against the pairs the independent detector jscpd reports (`npx jscpd`).

    python scripts/eval_clones.py --work DIR
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import keyword
import random
import subprocess
import sys
import textwrap
import tokenize
from itertools import combinations
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from eval_dead_code import files_under  # noqa: E402
from evalcommon import PINNED, ROOT, proportion, snapshot, write_result  # noqa: E402

THRESHOLD = 0.85
MIN_LINES, MIN_TOKENS = 5, 40  # the product's published size floor
PER_STRATUM = 100
JSCPD = "jscpd@4"
_SKIP = {tokenize.COMMENT, tokenize.NL, tokenize.ENCODING, tokenize.ENDMARKER}

_LAYOUT = {"NEWLINE", "INDENT", "DEDENT"}
Key = tuple[str, int]  # (file, line of `def`)


def tokens(source: str) -> list[str]:
    """Normalised tokens: identifiers and literals abstracted, comments and docstring dropped."""
    source = textwrap.dedent(source)
    drop: set[int] = set()
    try:
        fn = ast.parse(source).body[0]
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and ast.get_docstring(fn):
            doc = fn.body[0]
            drop = set(range(doc.lineno, (doc.end_lineno or doc.lineno) + 1))
    except (SyntaxError, IndexError):
        pass
    out: list[str] = []
    for t in tokenize.generate_tokens(io.StringIO(source).readline):
        if t.type in _SKIP or (t.start[0] in drop and t.type != tokenize.INDENT):
            continue
        if t.type == tokenize.NAME and t.string in ("True", "False", "None"):
            out.append("LIT")  # type 2 ignores literal values, constants included
        elif t.type == tokenize.NAME:
            out.append(t.string if keyword.iskeyword(t.string) else "ID")
        elif t.type == tokenize.NUMBER or t.type == tokenize.STRING:
            out.append("LIT")
        elif t.type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT):
            out.append(tokenize.tok_name[t.type])
        else:
            out.append(t.string)
    return out


def shingles(toks: list[str]) -> frozenset[tuple[str, ...]]:
    """The set of 5-token windows."""
    return frozenset(tuple(toks[i : i + 5]) for i in range(len(toks) - 4))


def similarity(a: list[str], b: list[str]) -> tuple[bool, float]:
    """(identical after normalisation, shingle Jaccard)."""
    x, y = shingles(a), shingles(b)
    return a == b, len(x & y) / len(x | y) if x | y else 0.0


def is_clone(a: list[str], b: list[str]) -> bool:
    """The labelling rule."""
    same, j = similarity(a, b)
    return same or j >= THRESHOLD


def functions(root: Path) -> dict[Key, tuple[int, list[str]]]:
    """(file, def line) -> (end line, tokens) of every function large enough to count."""
    out: dict[Key, tuple[int, list[str]]] = {}
    for path in files_under(root, ".py"):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
        except (SyntaxError, UnicodeDecodeError, ValueError):
            continue
        lines = text.split("\n")
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef):
                end = n.end_lineno or n.lineno
                if end - n.lineno + 1 < MIN_LINES:
                    continue
                toks = tokens("\n".join(lines[n.lineno - 1 : end]))
                # the size floor counts code tokens: layout tokens would let smaller functions in
                if sum(t not in _LAYOUT for t in toks) >= MIN_TOKENS:
                    out[(rel, n.lineno)] = (end, toks)
    return out


def nested(a: Key, b: Key, fns: dict[Key, tuple[int, list[str]]]) -> bool:
    """One function lies inside the other: not a clone pair."""
    return a[0] == b[0] and (
        a[1] <= b[1] and fns[b][0] <= fns[a][0] or b[1] <= a[1] and fns[a][0] <= fns[b][0]
    )


def key_of(member: dict[str, Any], root: Path, fns: dict[Key, Any]) -> Key | None:
    """The oracle's function for an AXIOM group member (decorators may precede `def`)."""
    path = Path(member["file_path"])
    rel = (path.relative_to(root) if path.is_absolute() else path).as_posix()
    inside = [k for k in fns if k[0] == rel and member["start_line"] <= k[1] <= member["end_line"]]
    return min(inside, key=lambda k: k[1]) if inside else None


def axiom_groups(root: Path) -> list[dict[str, Any]]:
    """The product's Python clone groups."""
    from axiom.cli import load_project
    from axiom.services import insights

    parsed, _ = load_project(root)
    return insights.clones([f for f in parsed if f.language == "python"])


def jscpd_pairs(root: Path, work: Path, fns: dict[Key, Any]) -> set[frozenset[Key]] | None:
    """Function pairs jscpd reports: a fragment pair covering >= 70% of both functions."""
    report = work / "jscpd-report.json"
    report.unlink(missing_ok=True)
    cmd = ["npx", "--yes", JSCPD, "--silent", "--reporters", "json", "--output", str(work)]
    cmd += ["--format", "python", "--min-tokens", str(MIN_TOKENS), "--min-lines", str(MIN_LINES)]
    cmd += ["--mode", "weak", str(root)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600, cwd=work)
        data = json.loads(report.read_text())
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"jscpd unavailable: {exc}", file=sys.stderr)
        return None

    def covered(side: dict[str, Any]) -> list[Key]:
        path = Path(side["name"])
        rel = (work / path).resolve().relative_to(root.resolve()).as_posix()
        lo, hi = side["start"], side["end"]
        return [
            k for k, (end, _) in fns.items()
            if k[0] == rel and (min(hi, end) - max(lo, k[1]) + 1) >= 0.7 * (end - k[1] + 1)
        ]  # fmt: skip

    pairs: set[frozenset[Key]] = set()
    for d in data["duplicates"]:
        a, b = covered(d["firstFile"]), covered(d["secondFile"])
        for x, y in zip(a, b, strict=False):  # fragments spanning several functions align in order
            if x != y and not nested(x, y, fns):
                pairs.add(frozenset((x, y)))
    return pairs


def components(groups: list[list[Key]]) -> dict[Key, Key]:
    """Union-find over groups: exact twins of a near member are found through their group."""
    parent: dict[Key, Key] = {}

    def find(k: Key) -> Key:
        while parent.setdefault(k, k) != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    for g in groups:
        for k in g[1:]:
            parent[find(k)] = find(g[0])
    return {k: find(k) for k in parent}


def stratum(kind: str, sim: float) -> str:
    """Sampling bucket of a reported pair."""
    if kind == "exact":
        return "exact"
    return "near 0.95-1.00" if sim >= 0.95 else "near 0.90-0.95" if sim >= 0.9 else "near 0.85-0.90"


def measure(name: str, work: Path) -> dict[str, Any]:
    """Reported pairs with their verdicts, and the oracle's and jscpd's pairs AXIOM found or not."""
    root = snapshot(name, work / "snap" / name)
    fns = functions(root)
    reported: list[dict[str, Any]] = []
    found: list[list[Key]] = []
    for g in axiom_groups(root):
        keys = [k for m in g["members"] if (k := key_of(m, root, fns))]
        found.append(keys)
        for a, b in combinations(keys, 2):
            same, j = similarity(fns[a][1], fns[b][1])
            reported.append(
                {"repo": name, "stratum": stratum(g["kind"], g["similarity"]),
                 "a": f"{a[0]}:{a[1]}", "b": f"{b[0]}:{b[1]}", "identical": same,
                 "jaccard": round(j, 3), "true": same or j >= THRESHOLD}
            )  # fmt: skip
    comp = components([g for g in found if g])

    def detected(a: Key, b: Key) -> bool:
        return a in comp and comp.get(a) == comp.get(b)

    def row(a: Key, b: Key) -> dict[str, Any]:
        same, j = similarity(fns[a][1], fns[b][1])
        return {"repo": name, "a": f"{a[0]}:{a[1]}", "b": f"{b[0]}:{b[1]}",
                "identical": same, "jaccard": round(j, 3), "found": detected(a, b)}  # fmt: skip

    sets = {k: shingles(v[1]) for k, v in fns.items()}
    truth = []
    for a, b in combinations(sorted(fns), 2):
        x, y = sets[a], sets[b]
        if min(len(x), len(y)) < THRESHOLD * max(len(x), len(y)) and fns[a][1] != fns[b][1]:
            continue
        if (fns[a][1] == fns[b][1] or len(x & y) >= THRESHOLD * len(x | y)) and not nested(
            a, b, fns
        ):
            truth.append(row(a, b))
    other = jscpd_pairs(root, work, fns)
    return {
        "functions": len(fns),
        "reported": reported,
        "truth": truth,
        "jscpd": None if other is None else [row(*sorted(p)) for p in sorted(other, key=sorted)],
    }


def summarise(per_repo: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Stratified precision (seeded sample) and recall against both oracles."""
    reported = [r for d in per_repo.values() for r in d["reported"]]
    strata: dict[str, Any] = {}
    sample: list[dict[str, Any]] = []
    for s in sorted({r["stratum"] for r in reported}):
        mine = [r for r in reported if r["stratum"] == s]
        picked = random.Random(0).sample(mine, min(PER_STRATUM, len(mine)))
        sample += picked
        strata[s] = {"reported": len(mine), "precision": proportion(
            sum(r["true"] for r in picked), len(picked))}  # fmt: skip

    def recall(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return proportion(sum(r["found"] for r in rows), len(rows))

    truth = [r for d in per_repo.values() for r in d["truth"]]
    have = [d["jscpd"] for d in per_repo.values() if d["jscpd"] is not None]
    other = [r for rows in have for r in rows]
    return {
        "precision": proportion(sum(r["true"] for r in sample), len(sample)),
        "strata": strata,
        "recall": recall(truth),
        "recall_type12": recall([r for r in truth if r["identical"]]),
        "recall_type3": recall([r for r in truth if not r["identical"]]),
        "recall_jscpd": recall(other) if have else None,
        "false_positives": [r for r in sample if not r["true"]],
        "misses": [r for r in truth if not r["found"]],
        "jscpd_misses": [r for r in other if not r["found"]],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "eval" / "clones" / "results.json")
    a = ap.parse_args(argv)
    work = a.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    per_repo = {name: measure(name, work) for name in PINNED}
    write_result(
        a.out,
        {
            "repos": {n: {"commit": PINNED[n][1], "functions": d["functions"]}
                      for n, d in per_repo.items()},
            "jscpd": JSCPD,
            **summarise(per_repo),
        },
    )  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
