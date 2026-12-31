# Measure the rule score and the CVE-class detectors on real fix commits of held-out repos.
"""Ground truth: the functions a published fix commit changed, in the snapshot before it (from
`git diff`, never from AXIOM). Only repos hashed into the held-out *test* split are used.

The labels are noisy: a fix commit touches about five functions on average and not all of them
are vulnerable, so results are also given for fixes that touch exactly one function.

Dependency: the commit list (which OSV advisories, which fix commits) comes from a dataset built
by `scripts/build_cve_dataset.py`. `--samples DATASET/samples` reads it; without it the list
recorded in eval/cve_rules/results.json is replayed. FILTERS below are applied here and by that
builder.

    python -I scripts/eval_cve_rules.py --work DIR [--samples DATASET/samples]

Repositories are untrusted: bare fetches read through `git cat-file`, never checked out, and
the two product features that run or send analysed code are forced off.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np

# Untrusted code must never execute or leave the machine, whatever the caller's environment says.
os.environ["AXIOM_PROPERTY_CHECKS"] = "0"
os.environ["AXIOM_LLM_PATCHES"] = "0"

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from eval_corpus import CLASS_OF  # noqa: E402
from evalcommon import ROOT, clustered, write_result  # noqa: E402

from axiom.cli import is_test_path  # noqa: E402
from axiom.services.ast_service import IGNORE_DIRS, MAX_FILE_BYTES, get_parser  # noqa: E402
from axiom.services.gnn_service import get_gnn  # noqa: E402
from axiom.services.patch_service import PatchGenerator  # noqa: E402

EXTS = {".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
        ".cjs": "javascript", ".ts": "typescript", ".tsx": "typescript"}  # fmt: skip
MAX_FILES, MAX_CHANGED, MAX_LINE = 3000, 20, 5000
GATE = 0.7
FILTERS = [
    f"snapshots with more than {MAX_FILES} source files are dropped",
    f"fixes changing more than {MAX_CHANGED} source files are dropped",
    f"files with a line over {MAX_LINE} characters (minified) or over MAX_FILE_BYTES are skipped",
    "tests, vendored directories and *.min.js are skipped; Python, JavaScript, TypeScript only",
    "a snapshot needs at least one changed function",
]
OUT = ROOT / "eval" / "cve_rules" / "results.json"
# CWE -> the vulnerability class a rule targets. CWEs not listed have no static rule.
CWE_CLASS = {
    "CWE-89": "sql_injection", "CWE-943": "nosql_injection", "CWE-77": "command_injection",
    "CWE-78": "command_injection", "CWE-88": "command_injection", "CWE-94": "code_injection",
    "CWE-95": "code_injection", "CWE-502": "deserialization", "CWE-22": "path_traversal",
    "CWE-23": "path_traversal", "CWE-36": "path_traversal", "CWE-98": "path_traversal",
    "CWE-918": "ssrf", "CWE-601": "open_redirect", "CWE-1336": "ssti", "CWE-79": "xss",
    "CWE-80": "xss", "CWE-611": "xxe", "CWE-113": "header_injection",
    "CWE-798": "hardcoded_secret", "CWE-295": "verify_disabled",
}  # fmt: skip
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")


def in_test_split(repo: str) -> bool:
    """The last 15% of the repo-name hash (the split scripts/train_gnn.py never trains on)."""
    name = repo.lower().rsplit("/", 1)[-1]
    return int(hashlib.sha256(name.encode()).hexdigest()[:8], 16) / 2**32 >= 0.85


def changed_lines(diff: str) -> dict[str, list[tuple[int, int]]]:
    """old path -> [(old start, old count)] of a `git diff --unified=0`."""
    out: dict[str, list[tuple[int, int]]] = {}
    path, header = None, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, header = None, True
        elif header and line.startswith("--- a/"):
            path = line[6:].rstrip("\t")
        elif m := _HUNK.match(line):
            header = False
            if path:
                out.setdefault(path, []).append((int(m[1]), int(m[2] or 1)))
    return out


def touched(spans: list[tuple[int, int]], hunks: list[tuple[int, int]]) -> set[int]:
    """Indices of the innermost functions holding a removed line or surrounding an insertion."""
    hit: set[int] = set()
    for start, count in hunks:
        for line in range(start, start + max(count, 1)):
            inside = [
                (hi - lo, i)
                for i, (lo, hi) in enumerate(spans)
                if lo <= line and (line <= hi if count else line < hi)
            ]
            if inside:
                hit.add(min(inside)[1])
    return hit


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    """Hardened git on a bare clone of an untrusted repository (https only, no prompts)."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"}
    safe = ["-c", "core.quotePath=false", "-c", "credential.helper=",
            "-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]  # fmt: skip
    return subprocess.run(
        ["git", "--git-dir", str(repo), *safe, *args],
        input=data, capture_output=True, check=True, timeout=180, env=env,
    ).stdout  # fmt: skip


def read_tree(repo: Path, rev: str) -> dict[str, str]:
    """Source files at `rev` (tests, vendored and minified code excluded), path -> text."""
    wanted: dict[str, str] = {}
    for entry in git(repo, "ls-tree", "-r", "-l", "-z", rev).split(b"\0"):
        if not entry:
            continue
        meta, _, raw = entry.partition(b"\t")
        mode, kind, sha, size = meta.split()
        path = raw.decode("utf-8", "replace")
        if (
            kind == b"blob" and mode != b"120000" and size.isdigit() and int(size) <= MAX_FILE_BYTES  # "BAD": filtered out
            and Path(path).suffix in EXTS and not path.endswith(".min.js")
            and not set(path.split("/")[:-1]) & set(IGNORE_DIRS) and not is_test_path(path)
        ):  # fmt: skip
            wanted[path] = sha.decode()
    if len(wanted) > MAX_FILES:
        return {}
    out = git(repo, "cat-file", "--batch", data="".join(f"{s}\n" for s in wanted.values()).encode())
    texts, pos = {}, 0
    for path in wanted:
        eol = out.index(b"\n", pos)
        length = int(out[pos:eol].split()[2])
        text = out[eol + 1 : eol + 1 + length].decode("utf-8", "replace")
        pos = eol + length + 2
        if not any(len(line) > MAX_LINE for line in text.split("\n")):
            texts[path] = text
    return texts


def score_snapshot(repo: Path, sha: str) -> dict[str, Any] | None:
    """Rule score and detected classes of every function in the parent of fix commit `sha`."""
    diff = git(repo, "diff", "--no-ext-diff", "--no-textconv", "-M", "--unified=0",
               f"{sha}^", sha).decode("utf-8", "replace")  # fmt: skip
    texts = read_tree(repo, f"{sha}^")
    hunks = {p: h for p, h in changed_lines(diff).items() if p in texts}
    if not hunks or len(hunks) > MAX_CHANGED:
        return None
    functions, positive = [], set()
    patch_classes: dict[str, set[str]] = {}
    for path, text in sorted(texts.items()):
        parsed = get_parser().parse_file(path, text)
        functions += parsed
        if path not in hunks:
            continue
        hit = touched([(f.start_line, f.end_line) for f in parsed], hunks[path])
        positive |= {parsed[i].id for i in hit}
        findings = PatchGenerator().generate(text, file_path=path, language=EXTS[Path(path).suffix])
        for i in hit:
            f = parsed[i]
            patch_classes[f.id] = {
                CLASS_OF[c.pattern] for c in findings
                if c.pattern in CLASS_OF and f.start_line <= c.line <= f.end_line
            }  # fmt: skip
    if not positive:
        return None
    graph = get_gnn().build_graph(functions)
    risk, label, vulnerable = [], [], []
    flagged: dict[str, int] = {}
    for node_id, node in graph.nodes.items():
        classes = {
            CLASS_OF[s] for s in node.features.get("signals", []) if s in CLASS_OF
        } | patch_classes.get(node_id, set())
        for c in {CLASS_OF[s] for s in node.features.get("signals", []) if s in CLASS_OF}:
            flagged[c] = flagged.get(c, 0) + 1
        risk.append(round(node.risk_score, 4))
        label.append(int(node_id in positive))
        if node_id in positive:
            vulnerable.append(
                {
                    "function": f"{node.file_path}:{node.label}",
                    "risk": round(node.risk_score, 4),
                    "classes": sorted(classes),
                }
            )
    return {"risk": risk, "label": label, "vulnerable": vulnerable, "flagged": flagged}


def process_repo(repo: str, fixes: list[dict[str, Any]], work: Path) -> list[dict[str, Any]]:
    """Score every listed fix commit of one repo; cached per repo in `work`."""
    cache = work / "scored" / f"{repo.replace('/', '__')}.json"
    if cache.exists():
        return list(json.loads(cache.read_text()))
    logging.disable(logging.ERROR)  # unparsable files are expected in the wild
    bare = work / "repos" / repo.replace("/", "__")
    shutil.rmtree(bare, ignore_errors=True)
    bare.mkdir(parents=True)
    out = []
    try:
        git(bare, "init", "--bare", "-q")
        for fix in fixes:
            url = f"https://github.com/{repo}.git"
            try:
                git(bare, "fetch", "-q", "--depth", "2", "--no-tags",
                    "--filter=blob:limit=1500001", url, fix["commit"])  # fmt: skip
                scored = score_snapshot(bare, fix["commit"])
            except (subprocess.SubprocessError, OSError, ValueError, RuntimeError) as exc:
                print(f"failed {repo}@{fix['commit'][:10]}: {type(exc).__name__}", file=sys.stderr)
                continue
            if scored:
                out.append({**fix, "repo": repo, **scored})
    finally:
        shutil.rmtree(bare, ignore_errors=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out))
    return out


def roc_auc(y: np.ndarray, s: np.ndarray) -> float:
    """Tie-aware ROC AUC."""
    pos = y > 0.5
    if pos.all() or not pos.any():
        return 0.5
    _, inverse, counts = np.unique(s, return_inverse=True, return_counts=True)
    ranks = (np.cumsum(counts) - (counts - 1) / 2)[inverse]
    n = float(pos.sum())
    return float((ranks[pos].sum() - n * (n + 1) / 2) / (n * (len(y) - n)))


def average_precision(y: np.ndarray, s: np.ndarray) -> float:
    """PR AUC, tied scores taken together."""
    if not (y > 0.5).any():
        return 0.0
    _, inverse = np.unique(-s, return_inverse=True)
    tp = np.cumsum(np.bincount(inverse, weights=(y > 0.5)))
    n = np.cumsum(np.bincount(inverse))
    return float((np.diff(tp, prepend=0) * tp / n).sum() / tp[-1])


def ranking(samples: list[dict[str, Any]], rounds: int) -> dict[str, dict[str, float]]:
    """ROC and PR AUC over all functions; intervals resample whole repos."""
    y = np.concatenate([s["label"] for s in samples]).astype(float)
    risk = np.concatenate([s["risk"] for s in samples]).astype(float)
    repo = np.concatenate([[s["repo"]] * len(s["label"]) for s in samples])
    groups = [np.flatnonzero(repo == r) for r in np.unique(repo)]
    rng = np.random.default_rng(0)
    draws = []
    for _ in range(rounds):
        idx = np.concatenate([groups[g] for g in rng.integers(len(groups), size=len(groups))])
        draws.append((roc_auc(y[idx], risk[idx]), average_precision(y[idx], risk[idx])))
    lo, hi = np.quantile(np.array(draws), [0.025, 0.975], axis=0)
    return {
        "roc_auc": {"value": roc_auc(y, risk), "lo": float(lo[0]), "hi": float(hi[0])},
        "pr_auc": {"value": average_precision(y, risk), "lo": float(lo[1]), "hi": float(hi[1])},
    }


def summarise(samples: list[dict[str, Any]], rounds: int = 500) -> dict[str, Any]:
    """Ranking quality (intervals resample whole repos) and per-class detection rates."""
    y = np.concatenate([s["label"] for s in samples]).astype(float)
    risk = np.concatenate([s["risk"] for s in samples]).astype(float)
    repo = np.concatenate([[s["repo"]] * len(s["label"]) for s in samples])
    single = [s for s in samples if sum(s["label"]) == 1]
    flagged = [
        {"repo": str(r), "hit": bool(label)}
        for r, label, v in zip(repo, y, risk, strict=True)
        if v >= GATE
    ]
    positives = [
        {"repo": str(r), "hit": bool(v >= GATE)}
        for r, label, v in zip(repo, y, risk, strict=True)
        if label
    ]
    return {
        "repos": len(set(repo)),
        "snapshots": len(samples),
        "functions": len(y),
        "positives": int(y.sum()),
        "positives_per_snapshot": float(y.sum()) / len(samples),
        "base_rate": float(y.mean()),
        **ranking(samples, rounds),
        "gate_precision": clustered(flagged, lambda r: r["hit"]),
        "gate_recall": clustered(positives, lambda r: r["hit"]),
        "cwe_detection": detection(samples),
        "single_function_fixes": {
            "snapshots": len(single),
            "roc_auc": ranking(single, rounds)["roc_auc"],
            "cwe_detection": detection(single),
        },
        "filters": FILTERS,
    }


def detection(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Share of fixes with a covered CWE where a changed function carries that class."""
    rows: list[dict[str, Any]] = []
    uncovered = 0
    for s in samples:
        classes = {CWE_CLASS[c] for c in s["cwe"] if c in CWE_CLASS}
        uncovered += not classes
        for cls in sorted(classes):
            rows.append(
                {
                    "repo": s["repo"],
                    "class": cls,
                    "found": any(cls in v["classes"] for v in s["vulnerable"]),
                    "where": f"{s['repo']}@{s['commit'][:10]} {s['vulnerable'][0]['function']}",
                }
            )
    by_class = {}
    for cls in sorted({r["class"] for r in rows}):
        mine = [r for r in rows if r["class"] == cls]
        by_class[cls] = {
            **clustered(mine, lambda r: r["found"]),
            "misses": [r["where"] for r in mine if not r["found"]],
        }
    return {
        **clustered(rows, lambda r: r["found"]),
        "snapshots_without_covered_cwe": uncovered,
        "by_class": by_class,
    }


def commit_list(samples: Path | None) -> list[dict[str, Any]]:
    """Test-split fix commits: from a built dataset, else from the last recorded run."""
    if samples is None:
        return list(json.loads(OUT.read_text())["commits"])
    rows = [r for p in sorted(samples.glob("*__*.json")) for r in json.loads(p.read_text())]
    return [
        {"repo": r["repo"], "commit": r["commit"], "cwe": r["cwe"]}
        for r in rows
        if in_test_split(r["repo"])
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--samples", type=Path)
    ap.add_argument("--jobs", type=int, default=2)
    a = ap.parse_args(argv)
    commits = commit_list(a.samples)
    by_repo: dict[str, list[dict[str, Any]]] = {}
    for c in commits:
        by_repo.setdefault(c["repo"], []).append({"commit": c["commit"], "cwe": c["cwe"]})
    done: list[dict[str, Any]] = []
    with ProcessPoolExecutor(a.jobs, max_tasks_per_child=1) as pool:
        futures = {pool.submit(process_repo, r, f, a.work): r for r, f in by_repo.items()}
        for i, future in enumerate(as_completed(futures), 1):
            try:
                done += future.result()
            except Exception as exc:  # one broken repository must not end the run
                print(f"{futures[future]} failed: {exc!r}", file=sys.stderr)
            if i % 10 == 0 or i == len(futures):
                print(f"{i}/{len(futures)} repos, {len(done)} snapshots", flush=True)
    write_result(OUT, {"split": "test", "listed": len(commits), **summarise(done),
                       "commits": commits})  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
