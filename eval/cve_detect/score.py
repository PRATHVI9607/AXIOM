# Recall of `axiom check` on real CVE pre-fix files (split.json), plus findings on clean repos.
"""Run with ``python -I``: the fetched files are untrusted and are only ever parsed.

``--fetch`` downloads the pre-fix files of split.json into ``--data`` (bare git objects,
never checked out). A hit is a finding of the advisory's class at risk >= 0.5 on a
function the fix changed (strict), or one non-guessed call edge from it (one-hop).
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import random
import subprocess
import sys
import tempfile
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from eval_corpus import classes_of  # noqa: E402

from axiom.cli import is_test_path, run_check  # noqa: E402
from axiom.services.ast_service import collect_source_files  # noqa: E402

GATE = 0.5 - 1e-9


def fetch(rows: list[dict[str, Any]], data: Path) -> None:
    """Write every row's pre-fix files under ``data/<i>/``."""
    with ThreadPoolExecutor(6) as ex:
        list(ex.map(lambda r: fetch_one(r, data), rows))


def fetch_one(r: dict[str, Any], data: Path) -> None:
    """One row, atomically: the folder appears only when every file is in it."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    done = data / str(r["i"])
    out = data / f"{r['i']}.part"  # renamed when complete: a killed fetch is redone
    if done.exists():
        return
    with tempfile.TemporaryDirectory() as tmp:

        def git(*a: str) -> bytes:
            cmd = ["git", "--git-dir", tmp, "-c", "protocol.allow=never"]
            cmd += ["-c", "protocol.https.allow=always", *a]
            return subprocess.run(cmd, capture_output=True, check=True, timeout=180, env=env).stdout

        git("init", "--bare", "-q")
        git("remote", "add", "origin", f"https://github.com/{r['repo']}.git")
        git("fetch", "-q", "--depth", "2", "--no-tags", "--filter=blob:limit=1500001",
            "origin", r["commit"])  # fmt: skip
        for p in r["hunks"]:
            if ".." in p.split("/") or p.startswith("/"):
                raise ValueError(f"unsafe path in split.json: {p}")
            (out / p).parent.mkdir(parents=True, exist_ok=True)
            (out / p).write_bytes(git("cat-file", "blob", f"{r['commit']}^:{p}"))
    out.rename(done)


def overlaps(lo: int, hi: int, hunks: list[list[int]]) -> bool:
    """Does the line span [lo, hi] touch any (start, count) hunk?"""
    return any(lo <= s + max(n, 1) - 1 and hi >= s for s, n in hunks)


def score_one(row: dict[str, Any], root: Path) -> dict[str, Any]:
    """strict / one-hop verdict for one fix commit."""
    if not root.is_dir():
        raise FileNotFoundError(f"{root}: run with --fetch")  # never score it as a miss
    parsed: dict[str, Any] = {}
    findings, _, base = run_check(root.resolve(), None, 0, parsed=parsed)
    graph = parsed["graph"]

    def rel(path: str) -> str:
        return Path(path).resolve().relative_to(base).as_posix()

    flagged = [
        f
        for f in findings
        if f.risk >= GATE
        and row["class"] in classes_of({"signals": f.signals, "patches": f.patches})
    ]
    vuln = {
        nid
        for nid, n in graph.nodes.items()
        if overlaps(n.start_line, n.end_line, row["hunks"].get(rel(n.file_path), []))
    }
    spots = {(f.file, f.line) for f in flagged}
    flagged_ids = {
        nid for nid, n in graph.nodes.items() if (rel(n.file_path), n.start_line) in spots
    }
    strict = any(
        overlaps(f.line, max(f.end_line or 0, f.line), row["hunks"].get(f.file, []))
        for f in flagged
    )
    near = any(
        (e.source in vuln and e.target in flagged_ids)
        or (e.target in vuln and e.source in flagged_ids)
        for e in graph.call_edges(include_guessed=False, refs=False)
    )
    return {
        "i": row["i"],
        "class": row["class"],
        "split": row["split"],
        "strict": strict,
        "hop": strict or near,
        "findings": sum(1 for f in findings if f.risk >= GATE and f.signals),
        "vuln": sorted(
            f"{rel(graph.nodes[n].file_path)}:{graph.nodes[n].start_line}" for n in vuln
        ),
    }


def interval(hits: list[bool], rounds: int = 2000) -> str:
    """Recall with a 95% bootstrap interval."""
    rng = random.Random(0)  # noqa: S311 (seeded resampling, not security)
    n = len(hits)
    means = sorted(sum(rng.choices(hits, k=n)) / n for _ in range(rounds))
    low, high = means[rounds // 40], means[-rounds // 40]
    return f"{sum(hits)}/{n}={sum(hits) / n:.2f} [{low:.2f},{high:.2f}]"


def report(results: list[dict[str, Any]]) -> None:
    """Per-class strict and one-hop recall."""
    by: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in results:
        by[r["class"]].append(r)
        by["ALL"].append(r)
    for cls, rows in sorted(by.items(), key=lambda kv: -len(kv[1])):
        print(
            f"{cls:18} strict {interval([r['strict'] for r in rows]):24}"
            f" one-hop {interval([r['hop'] for r in rows])}"
        )


def clean(repos: list[Path]) -> None:
    """Security findings on repositories with no known vulnerability, per KLOC."""
    for repo in repos:
        findings, _, _ = run_check(repo.resolve(), None, 0)
        sec = [f for f in findings if f.risk >= GATE and classes_of({"signals": f.signals})]
        loc = sum(
            Path(p).read_text(errors="ignore").count("\n")
            for p in collect_source_files(str(repo))
            if not is_test_path(Path(p).resolve().relative_to(repo.resolve()).as_posix())
        )
        print(f"clean {repo.name}: {len(sec)} findings, {1000 * len(sec) / max(loc, 1):.3f}/KLOC")
        for f in sec:
            print(f"  {repo.name}:{f.file}:{f.line}:{sorted(f.signals)}")


def main() -> None:
    """Score the chosen split and/or the clean repos."""
    warnings.simplefilter("ignore", SyntaxWarning)  # raised while parsing the fetched files
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, help="directory holding one folder per split row")
    ap.add_argument("--split", choices=["dev", "test", "fresh", "all"], default="dev")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--out", type=Path, help="write per-commit results as JSON")
    ap.add_argument("--clean", type=Path, nargs="*", default=[])
    args = ap.parse_args()
    if args.data:
        name = "fresh.json" if args.split == "fresh" else "split.json"
        rows = json.loads((HERE / name).read_text())
        rows = [r for r in rows if args.split in ("all", r["split"])]
        if args.fetch:
            fetch(rows, args.data)
        results = [score_one(r, args.data / str(r["i"])) for r in rows]
        if args.out:
            args.out.write_text(json.dumps(results))
        report(results)
    clean(args.clean)


if __name__ == "__main__":
    main()
