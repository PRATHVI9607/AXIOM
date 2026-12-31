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
import difflib
import hashlib
import io
import json
import keyword
import random
import re
import shutil
import subprocess
import sys
import textwrap
import tokenize
from itertools import combinations
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from eval_dead_code import files_under  # noqa: E402
from evalcommon import PINNED, ROOT, clustered, snapshot, write_result  # noqa: E402

THRESHOLD = 0.85
MIN_LINES, MIN_TOKENS = 5, 40  # the product's published size floor
PER_STRATUM = 100
JSCPD_PIN = ROOT / "eval" / "clones" / "jscpd"  # package.json + lock with integrity hashes
LABELS = ROOT / "eval" / "clones" / "labels.json"
SHEET = ROOT / "eval" / "clones" / "to_label.md"
OFFSET_SLACK = 2  # lines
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


def load_parsed(root: Path) -> list[tuple[str, Any]]:
    """(relative file, function) as the product parses the repository."""
    from axiom.cli import load_project

    out = []
    for f in load_project(root)[0]:
        if f.language == "python":
            path = Path(f.file_path)
            out.append(((path.relative_to(root) if path.is_absolute() else path).as_posix(), f))
    return out


def axiom_groups(root: Path) -> list[dict[str, Any]]:
    """The product's Python clone groups."""
    from axiom.services import insights

    return insights.clones([f for _, f in load_parsed(root)])


def install_jscpd(work: Path) -> tuple[Path, str]:
    """`npm ci` of the committed lock (npm verifies every integrity hash) -> binary, version."""
    target = work / "jscpd"
    target.mkdir(parents=True, exist_ok=True)
    for name in ("package.json", "package-lock.json"):
        shutil.copy(JSCPD_PIN / name, target / name)
    subprocess.run(
        ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=target, check=True, capture_output=True, timeout=600,
    )  # fmt: skip
    lock = json.loads((target / "package-lock.json").read_text())["packages"]
    pin = lock["node_modules/jscpd"]
    return target / "node_modules" / ".bin" / "jscpd", f"{pin['version']} {pin['integrity']}"


def aligned(a: list[Key], b: list[Key], start_a: int, start_b: int) -> list[tuple[Key, Key]]:
    """Functions of two duplicated fragments that sit at the same offset inside their fragment.

    Pairing by list position would marry unrelated functions when one side covers more of them.
    """
    return [
        (x, y)
        for x in a
        for y in b
        if x != y and abs((x[1] - start_a) - (y[1] - start_b)) <= OFFSET_SLACK
    ]


def jscpd_pairs(root: Path, work: Path, fns: dict[Key, Any], binary: Path) -> set[frozenset[Key]]:
    """Function pairs jscpd reports: a fragment pair covering >= 70% of both functions."""
    report = work / "jscpd-report.json"
    report.unlink(missing_ok=True)
    cmd = [str(binary), "--silent", "--reporters", "json", "--output", str(work)]
    cmd += ["--format", "python", "--min-tokens", str(MIN_TOKENS), "--min-lines", str(MIN_LINES)]
    cmd += ["--mode", "weak", str(root)]
    subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600, cwd=work)
    data = json.loads(report.read_text())

    def covered(side: dict[str, Any]) -> list[Key]:
        rel = (work / side["name"]).resolve().relative_to(root.resolve()).as_posix()
        lo, hi = side["start"], side["end"]
        return [
            k for k, (end, _) in fns.items()
            if k[0] == rel and (min(hi, end) - max(lo, k[1]) + 1) >= 0.7 * (end - k[1] + 1)
        ]  # fmt: skip

    pairs: set[frozenset[Key]] = set()
    for d in data["duplicates"]:
        first, second = d["firstFile"], d["secondFile"]
        for x, y in aligned(covered(first), covered(second), first["start"], second["start"]):
            if not nested(x, y, fns):
                pairs.add(frozenset((x, y)))
    return pairs


def axiom_cause(a: Any, b: Any) -> str:
    """Why the product missed a pair, from its own eligibility rules (a diagnostic, not truth)."""
    from axiom.services import insights

    if a is None or b is None:
        return "not parsed by AXIOM"
    if insights._delegates(a) or insights._delegates(b):
        return "delegating wrapper, skipped on purpose"
    x, y = insights._tokens(a.source_text), insights._tokens(b.source_text)
    if min(len(x), len(y)) < MIN_TOKENS:
        return "below AXIOM's token floor"
    j = similarity(x, y)[1]
    if j >= THRESHOLD:
        return "eligible and similar in AXIOM's tokens: lost in grouping"
    return f"AXIOM's tokenizer scores it {'0.75-0.85' if j >= 0.75 else 'below 0.75'}"


def lexical_candidates(root: Path, fns: dict[Key, tuple[int, list[str]]]) -> list[tuple[Key, Key]]:
    """Pairs whose raw lines look alike (difflib): a candidate source for hand labelling that
    uses neither AXIOM nor the shingle rule."""
    bodies = {}
    for key, (end, _) in fns.items():
        lines = (root / key[0]).read_text(encoding="utf-8").split("\n")[key[1] - 1 : end]
        bodies[key] = [x.strip() for x in lines if x.strip()]
    out = []
    for a, b in combinations(sorted(fns), 2):
        matcher = difflib.SequenceMatcher(None, bodies[a], bodies[b], autojunk=False)
        if (
            matcher.real_quick_ratio() >= 0.6
            and matcher.quick_ratio() >= 0.6
            and matcher.ratio() >= 0.6
            and not nested(a, b, fns)
        ):
            out.append((a, b))
    return out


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


def measure(name: str, work: Path, jscpd: Path) -> dict[str, Any]:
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
    parsed: dict[str, list[Any]] = {}
    for f in load_parsed(root):
        parsed.setdefault(f[0], []).append(f[1])

    def product(k: Key) -> Any:
        inside = [f for f in parsed.get(k[0], []) if f.start_line <= k[1] <= f.end_line]
        return max(inside, key=lambda f: f.start_line, default=None)

    def detected(a: Key, b: Key) -> bool:
        return a in comp and comp.get(a) == comp.get(b)

    def row(a: Key, b: Key) -> dict[str, Any]:
        same, j = similarity(fns[a][1], fns[b][1])
        out = {"repo": name, "a": f"{a[0]}:{a[1]}", "b": f"{b[0]}:{b[1]}",
               "identical": same, "jaccard": round(j, 3), "found": detected(a, b)}  # fmt: skip
        if not out["found"]:
            out["cause"] = axiom_cause(product(a), product(b))
        return out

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
    other = jscpd_pairs(root, work, fns, jscpd)
    reported_keys = {frozenset(p) for g in found for p in combinations(g, 2)}
    return {
        "candidates": [
            {
                "repo": name,
                "a": f"{a[0]}:{a[1]}",
                "b": f"{b[0]}:{b[1]}",
                "found": detected(a, b),
                "reported": frozenset((a, b)) in reported_keys,
            }
            for a, b in lexical_candidates(root, fns)
        ],
        "functions": len(fns),
        "reported": reported,
        "truth": truth,
        "jscpd": [row(*sorted(p)) for p in sorted(other, key=sorted)],
    }


def draw_labels(
    per_repo: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """The seeded samples to judge, shuffled, and which sample(s) each pair belongs to.

    The second value is the key: it is derived again at scoring time and never written where
    the labeller can see it.
    """
    reported = [r for d in per_repo.values() for r in d["reported"]]
    candidates = [r for d in per_repo.values() for r in d["candidates"]]
    rng = random.Random(1)
    rows: dict[str, dict[str, Any]] = {}
    key: dict[str, set[str]] = {}
    for tag, pool, size in (("reported", reported, 40), ("candidate", candidates, 60)):
        for r in rng.sample(pool, min(size, len(pool))):
            ident = hashlib.sha256(f"{r['repo']} {r['a']} {r['b']}".encode()).hexdigest()[:8]
            row = {"id": ident, "repo": r["repo"], "a": r["a"], "b": r["b"], "verdict": None}
            rows.setdefault(ident, row)
            key.setdefault(ident, set()).add(tag)
    shuffled = list(rows.values())
    rng.shuffle(shuffled)
    return shuffled, {i: sorted(tags) for i, tags in key.items()}


def body(source: Path, line: int) -> str:
    """The whole function defined at `line`, without docstring and decorators."""
    for n in ast.walk(ast.parse(source.read_text())):
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.lineno == line:
            if ast.get_docstring(n) and len(n.body) > 1:
                n.body = n.body[1:]
            n.decorator_list = []
            return ast.unparse(n)
    raise ValueError(f"no function at {source}:{line}")


def render_sheet(pairs: list[dict[str, Any]], snap: Path) -> str:
    """The blind labelling sheet: whole functions, no hint of who proposed a pair."""
    out = [
        "# Clone pairs to label (blind, one owner)",
        "",
        "Write `clone`, `not` or `unsure` after each verdict line. clone = at least 70% of the",
        "longer body's statements correspond one to one (names, literals or small edits may",
        "differ), so a fix to one would likely be needed in the other.",
    ]
    for r in pairs:
        out += ["", f"## {r['id']}", "verdict:"]
        for side in (r["a"], r["b"]):
            file, line = side.rsplit(":", 1)
            code = body(snap / r["repo"] / file, int(line))
            out += ["", f"`{r['repo']}/{side}`", "", "```python", code, "```"]
    return "\n".join(out) + "\n"


def parse_sheet(text: str) -> dict[str, str | None]:
    """Verdict per pair id as written in the sheet; None where it is still blank."""
    out: dict[str, str | None] = {}
    for ident, verdict in re.findall(r"^## (\w+)\nverdict:[ \t]*(.*)$", text, re.M):
        verdict = verdict.strip().lower()
        if verdict not in ("", "clone", "not", "unsure"):
            raise ValueError(f"pair {ident}: unknown verdict {verdict!r}")
        out[ident] = verdict or None
    return out


def committed_labels(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The owner's verdicts once every sheet row is filled, else the unreviewed ones."""
    got = parse_sheet(SHEET.read_text()) if SHEET.exists() else {}
    ids = {r["id"] for r in rows}
    got = {i: v for i, v in got.items() if i in ids}  # eval_semantic_clones.py appends its own
    if got and set(got) != ids:
        raise ValueError(f"{SHEET} does not match the drawn pairs; redraw it")
    if got and all(got.values()):
        pairs = [r | {"verdict": got[r["id"]]} for r in rows]
        return {"labelled_by": "the owner, from the blind sheet", "blind_human": True,
                "pairs": pairs}  # fmt: skip
    return json.loads(LABELS.read_text()) if LABELS.exists() else None


def judged(
    per_repo: dict[str, dict[str, Any]], labels: dict[str, Any], key: dict[str, list[str]]
) -> dict[str, Any]:
    """Precision and recall against hand verdicts; `unsure` counts for neither."""
    seen = {(r["repo"], r["a"], r["b"]): r for d in per_repo.values() for r in d["candidates"]}
    rows = [r for r in labels["pairs"] if r["verdict"] in ("clone", "not")]
    precision = [r for r in rows if "reported" in key.get(r["id"], [])]
    truth = [
        seen[pair] | {"repo": r["repo"]}
        for r in rows
        if "candidate" in key.get(r["id"], [])
        and r["verdict"] == "clone"
        and (pair := (r["repo"], r["a"], r["b"])) in seen
    ]
    return {
        "labelled_by": labels["labelled_by"],
        "blind_human": labels["blind_human"],
        "unsure": sum(r["verdict"] == "unsure" for r in labels["pairs"]),
        "precision": clustered(precision, lambda r: r["verdict"] == "clone"),
        "recall": clustered(truth, lambda r: bool(r["found"])),
        "misses": [r for r in truth if not r["found"]],
    }


def summarise(per_repo: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Spec conformance (stratified precision, all-pairs recall), jscpd and hand labels."""
    reported = [r for d in per_repo.values() for r in d["reported"]]
    strata: dict[str, Any] = {}
    sample: list[dict[str, Any]] = []
    for s in sorted({r["stratum"] for r in reported}):
        mine = [r for r in reported if r["stratum"] == s]
        picked = random.Random(0).sample(mine, min(PER_STRATUM, len(mine)))
        sample += picked
        strata[s] = {"reported": len(mine), "precision": clustered(picked, lambda r: r["true"])}

    def recall(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return clustered(rows, lambda r: r["found"])

    rows, key = draw_labels(per_repo)
    labels = committed_labels(rows)
    truth = [r for d in per_repo.values() for r in d["truth"]]
    other = [r for d in per_repo.values() for r in d["jscpd"]]
    return {
        "precision": clustered(sample, lambda r: r["true"]),
        "strata": strata,
        "recall": recall(truth),
        "recall_type12": recall([r for r in truth if r["identical"]]),
        "recall_type3": recall([r for r in truth if not r["identical"]]),
        "recall_jscpd": recall(other),
        "labelled": judged(per_repo, labels, key) if labels else None,
        "false_positives": [r for r in sample if not r["true"]],
        "misses": [r for r in truth if not r["found"]],
        "jscpd_misses": [r for r in other if not r["found"]],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument(
        "--draw-labels", action="store_true", help="rewrite the blind sheet to_label.md"
    )
    ap.add_argument("--out", type=Path, default=ROOT / "eval" / "clones" / "results.json")
    a = ap.parse_args(argv)
    work = a.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    jscpd, version = install_jscpd(work)
    per_repo = {name: measure(name, work, jscpd) for name in PINNED}
    if a.draw_labels:
        if SHEET.exists() and any(parse_sheet(SHEET.read_text()).values()):
            raise SystemExit(f"{SHEET} already holds verdicts; move it away first")
        SHEET.write_text(render_sheet(draw_labels(per_repo)[0], work / "snap"))
    write_result(
        a.out,
        {
            "repos": {n: {"commit": PINNED[n][1], "functions": d["functions"]}
                      for n, d in per_repo.items()},
            "jscpd": version,
            **summarise(per_repo),
        },
    )  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
