# Summary-diff impact against today's blast radius, on commits that really broke tests.
"""For the commits of a repository that change Python functions under src/: run the suite at the
parent, then with only the commit's source changes applied (tests stay at the parent). The tests
that passed and no longer do are the label. Both systems start from the same changed functions
on the parent's graph, and are scored on the test functions they reach.

    python scripts/eval_impact.py click requests --python venv/bin/python -n 4

--python is an interpreter that can run both test suites (pytest, pytest-httpbin, and
pytest-xdist for -n). AXIOM runs under the interpreter running this script.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import evalcommon  # noqa: E402
from eval_relations import load  # noqa: E402
from eval_test_selection import git, run_suite  # noqa: E402

from axiom.services.effects import Program, changes_between, impact  # noqa: E402
from axiom.services.gnn_service import IntentGraph  # noqa: E402
from axiom.services.predict_service import FailurePredictor  # noqa: E402

OUT = evalcommon.ROOT / "eval" / "impact" / "results.json"
WIDTHS = (0, 300)  # against the default cap: does the choice matter at all?
SYSTEMS = (
    "blast_radius",  # today: every caller, transitively
    "summary_diff",
    "call_plus_summary",
    *(f"summary_diff_width_{w}" for w in WIDTHS),
)


def test_ids(program: Program) -> dict[str, str]:
    """pytest node id -> function id."""
    out = {}
    for fid, f in program.functions.items():
        rel = f.file_path.removeprefix(f"{program.root}/")
        out[f"{rel}::{f.qualified_name.replace('.', '::')}"] = fid
    return out


def predict(graph: IntentGraph, old: Program, new: Program) -> dict[str, Any]:
    """The function ids each system reaches from the functions that changed."""
    changes = changes_between(old, new)
    found = impact(graph, old, changes)
    predictor = FailurePredictor()
    blast = {
        e["function_id"]
        for c in changes
        if c.function_id in graph.nodes
        for e in predictor.predict_blast_radius(graph, c.function_id, top_k=len(graph.nodes))
    }
    return {
        "changes": changes,
        "summary_diff": {i.function_id: i.channel for i in found},
        "blast_radius": blast,
        "call_plus_summary": blast | {i.function_id for i in found},
        **{
            f"summary_diff_width_{w}": {i.function_id for i in impact(graph, old, changes, w)}
            for w in WIDTHS
        },
    }


def evaluate(repo: Path, commit: str, python: str, extra: list[str]) -> dict[str, Any] | None:
    """One commit's counts; None when it changes no function or breaks no test."""
    parent = git(repo, "rev-parse", f"{commit}^").strip()
    git(repo, "checkout", "-qf", "--detach", parent)
    git(repo, "clean", "-qfdx")
    patch = git(repo, "diff", "--binary", parent, commit, "--", "src")
    graph, old = load(repo)
    subprocess.run(["git", "apply", "-"], cwd=repo, input=patch, text=True, check=True)
    _, new = load(repo)
    predicted = predict(graph, old, new)
    if not predicted["changes"]:
        return None
    after = run_suite(repo, python, "src", *extra)
    git(repo, "checkout", "-qf", parent, "--", "src")
    git(repo, "clean", "-qfdx")
    before = run_suite(repo, python, "src", *extra)
    if not before:  # a broken environment must not read as "no test broke"
        raise RuntimeError(f"no test passes at {parent[:10]}: check --python")
    ids = test_ids(old)
    changed = {c.function_id for c in predicted["changes"]}
    universe = {ids[t] for t in before if t in ids} - changed
    broken = {ids[t] for t in before - after if t in ids} - changed
    if not broken:
        return None
    row: dict[str, Any] = {
        "repo": repo.name,
        "commit": commit[:10],
        "subject": git(repo, "log", "-1", "--format=%s", commit).strip(),
        "changed": len(changed),
        "kinds": Counter(k for c in predicted["changes"] for k in c.kinds),
        "tests": len(universe),
        "broken": len(broken),
        "broken_unmapped": sum(t not in ids for t in before - after),
    }
    for system in SYSTEMS:
        reached = set(predicted[system]) & universe
        row[system] = {"reached": len(reached), "hit": len(reached & broken)}
    row["channels"] = {
        channel: [
            sum(c == channel and f in broken for f, c in predicted["summary_diff"].items()),
            sum(c == channel and f in universe for f, c in predicted["summary_diff"].items()),
        ]
        for channel in sorted(set(predicted["summary_diff"].values()))
    }
    return row


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Pooled precision and recall per system; commits are the clusters of the interval."""
    out: dict[str, Any] = {"commits": len(rows)}
    for system in SYSTEMS:
        out[system] = {}
        for name, total in (("precision", "reached"), ("recall", "broken")):
            pairs = [
                (r[system]["hit"], r[system]["reached"] if total == "reached" else r["broken"])
                for r in rows
            ]
            out[system][name] = evalcommon.proportion(
                sum(k for k, _ in pairs), sum(n for _, n in pairs), pairs
            )
    channels: dict[str, list[int]] = {}
    for r in rows:
        for channel, (hit, reached) in r["channels"].items():
            total = channels.setdefault(channel, [0, 0])
            total[0] += hit
            total[1] += reached
    out["summary_diff_hit_and_reached_by_channel"] = channels
    return out


def main() -> int:
    """Collect labelled commits of each repository and write the comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repos", nargs="+", choices=sorted(evalcommon.PINNED))
    parser.add_argument("--commits", type=int, default=30, help="labelled commits per repository")
    parser.add_argument("--scan", type=int, default=300, help="commits looked at per repository")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("-n", "--jobs", default="", help="pytest-xdist workers")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    rows: list[dict[str, Any]] = []
    if args.out.is_file():  # repositories are run one at a time
        kept = json.loads(args.out.read_text(encoding="utf-8"))["rows"]
        rows = [r for r in kept if r["repo"] not in args.repos]
    extra = ["-n", args.jobs] if args.jobs else []
    python = os.path.abspath(args.python)  # resolving a venv's symlink would leave it
    with tempfile.TemporaryDirectory(prefix="axiom-impact-") as tmp:
        for name in args.repos:
            repo = evalcommon.snapshot(name, Path(tmp) / name)
            log = git(repo, "log", "--no-merges", "--format=%H", "--", "src/*.py").split()
            labelled = 0
            for commit in log[: args.scan]:
                if labelled >= args.commits:
                    break
                try:
                    row = evaluate(repo, commit, python, extra)
                except (subprocess.CalledProcessError, SyntaxError, RuntimeError) as exc:
                    print(f"{commit[:10]} skipped: {exc}", file=sys.stderr)
                    continue
                if row is None:
                    continue
                labelled += 1
                rows.append(row)
                print(
                    f"{name} {row['commit']} broken={row['broken']} "
                    + " ".join(f"{s}={row[s]['hit']}/{row[s]['reached']}" for s in SYSTEMS),
                    flush=True,
                )
                evalcommon.write_result(args.out, {**summarise(rows), "rows": rows})
    if not rows:
        print("no commit gave a label", file=sys.stderr)
        return 1
    print(json.dumps(summarise(rows), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
