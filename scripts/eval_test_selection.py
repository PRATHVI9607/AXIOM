"""Measure test selection (static, coverage, union) on the historical commits of a repository.

For each of the last N commits C that changed functions under --src, with P its parent:
record per-test coverage at P, apply C's source changes only (tests stay at P), select, and then
find the truly affected tests by running the whole suite twice: on that tree, and on it with a
fault put into every changed function. A test is affected if it passes at P and not there.

    python scripts/eval_test_selection.py --repo ~/src/click --python venv/bin/python -n 15

The repository is cloned; the original is never touched. --python is an interpreter that can run
its tests (pytest and pytest-cov installed). AXIOM runs under the interpreter running this
script.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

# an Exception: a BaseException skips `finally`-style resets and leaks state into later tests
FAULT = 'raise type("AxiomFault", (Exception,), {})()'
_OUTCOME = re.compile(r"^(PASSED|FAILED|ERROR) ([^\[ ]+)")
_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


def git(repo: Path, *args: str) -> str:
    """Output of a git command in `repo`."""
    cmd = ["git", "-c", "user.name=eval", "-c", "user.email=eval@local", *args]
    return subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True).stdout


def run_suite(repo: Path, python: str, src: str, *extra: str) -> set[str]:
    """Test functions that passed, every parameter set of them."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_", "PYTEST_"))}
    env["PYTHONPATH"] = str(repo / src)
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # a same-second edit must not meet a stale .pyc
    cmd = [python, "-m", "pytest", "-q", "-rA", "--rootdir", ".", "-p", "no:cacheprovider"]
    cmd += ["--continue-on-collection-errors", "--color=no", *extra]
    try:
        out = subprocess.run(
            cmd, cwd=repo, env=env, capture_output=True, text=True, timeout=900, check=False
        ).stdout
    except subprocess.TimeoutExpired:
        return set()  # a hang: nothing passed
    passed: set[str] = set()
    failed: set[str] = set()
    for line in out.splitlines():
        if found := _OUTCOME.match(line):
            (passed if found[1] == "PASSED" else failed).add(found[2])
    return passed - failed


def impact(repo: Path, base: str, *args: str) -> dict[str, Any]:
    """`axiom impact --format json`."""
    cmd = [sys.executable, "-m", "axiom.cli", "impact", str(repo), "--base", base]
    out = subprocess.run(
        [*cmd, "--format", "json", *args], check=True, capture_output=True, text=True
    ).stdout
    result: dict[str, Any] = json.loads(out)
    return result


def inject_faults(repo: Path, base: str, src: str) -> int:
    """Make every function changed since `base` raise on entry; how many were changed."""
    count = 0
    for name in git(repo, "diff", "--name-only", "--diff-filter=AMR", base, "--", src).split():
        if not name.endswith(".py"):
            continue
        hunks = _HUNK.findall(git(repo, "diff", "--unified=0", base, "--", name))
        changed = [(int(a), int(a) + max(int(n or 1), 1) - 1) for a, n in hunks]
        path = repo / name
        lines = path.read_text(encoding="utf-8").split("\n")
        functions = [
            f
            for f in ast.walk(ast.parse("\n".join(lines)))
            if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        hit: dict[int, ast.FunctionDef | ast.AsyncFunctionDef] = {}
        for a, b in changed:
            inside = [f for f in functions if f.lineno <= b and a <= (f.end_lineno or 0)]
            if inside:  # the innermost one
                f = max(inside, key=lambda f: f.lineno)
                hit[f.lineno] = f
        for f in sorted(hit.values(), key=lambda f: f.lineno, reverse=True):
            first = f.body[0]
            indent = lines[first.lineno - 1][: first.col_offset]
            if indent.strip():
                continue  # a body on the `def` line
            line = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))])
            lines.insert(line - 1, indent + FAULT)
            count += 1
        path.write_text("\n".join(lines), encoding="utf-8")
    return count


def evaluate(repo: Path, commit: str, python: str, src: str) -> dict[str, Any] | None:
    """One commit's numbers, or None if it gives no ground truth."""
    parent = git(repo, "rev-parse", f"{commit}^").strip()
    git(repo, "checkout", "-qf", "--detach", parent)
    git(repo, "clean", "-qfdx")
    patch = git(repo, "diff", "--binary", parent, commit, "--", src)
    universe = run_suite(repo, python, src)
    record = [sys.executable, "-m", "axiom.cli", "impact", str(repo), "--record-coverage", "--"]
    record += [python, "-m", "pytest", "-q", "--rootdir", ".", "-p", "no:cacheprovider"]
    record += ["--continue-on-collection-errors", "--cov=.", "--cov-context=test", "--cov-report="]
    env = {**os.environ, "PYTHONPATH": str(repo / src), "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run(record, check=True, capture_output=True, env=env)
    subprocess.run(["git", "apply", "-"], cwd=repo, input=patch, text=True, check=True)
    git(repo, "add", "--", src)
    git(repo, "commit", "-qm", f"source changes of {commit}")

    static = impact(repo, parent, "--coverage", os.devnull + ".none")
    union = impact(repo, parent)
    fast = impact(repo, parent, "--mode", "fast")
    if fast["mode"] != "fast":
        raise RuntimeError(f"{commit}: fast mode unused: {fast['mode_note']}")
    if not union["coverage"]["used"]:
        raise RuntimeError(f"{commit}: coverage unused: {union['coverage']['reason']}")
    broken = universe - run_suite(repo, python, src)
    faults = inject_faults(repo, parent, src)
    truth = broken | (universe - run_suite(repo, python, src)) if faults else broken
    if not truth:
        return None

    def ids(result: dict[str, Any], source: str | None = None) -> set[str]:
        if source is None and result["run_all"]:
            return universe
        picked = result["tests"]
        return {t["node_id"] for t in picked if source is None or source in t["sources"]}

    selections = {
        "static": ids(static),
        "coverage": ids(union, "coverage"),
        "union": ids(union),
        "fast": ids(fast),
        "fast_listed": ids({**fast, "run_all": False}),
        # without --fail-safe the CLI prints only the listed tests, whatever run_all says
        "static_listed": ids(static, "static"),
        "union_listed": ids({**union, "run_all": False}),
    }
    row: dict[str, Any] = {
        "commit": commit[:10],
        "subject": git(repo, "log", "-1", "--format=%s", commit).strip(),
        "tests": len(universe),
        "affected": len(truth),
        "faults": faults,
        "run_all": {k: r["run_all"] for k, r in zip(RUNS, (static, fast, union), strict=True)},
        "dropped_from_static": sorted((selections["static"] & truth) - selections["union"]),
    }
    for name, chosen in selections.items():
        row[name] = {
            "recall": round(len(chosen & truth) / len(truth), 4),
            "selected": round(len(chosen & universe) / len(universe), 4),
            "missed": sorted(truth - chosen)[:5],
        }
    return row


RUNS = ("static", "fast", "union")
SELECTORS = ("static", "fast", "fast_listed", "coverage", "union", "static_listed", "union_listed")


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Means over the commits, per selector."""
    out: dict[str, Any] = {"commits": len(rows)}
    for name in SELECTORS:
        out[name] = {
            key: round(sum(r[name][key] for r in rows) / len(rows), 4)
            for key in ("recall", "selected")
        }
        out[name]["commits_missing_tests"] = sum(r[name]["recall"] < 1 for r in rows)
    for name in SELECTORS:  # recall says nothing about a commit whose whole suite was selected
        narrow = [r for r in rows if r[name]["selected"] < 1]
        out[name]["narrowed"] = {
            "commits": len(narrow),
            "recall": (
                round(sum(r[name]["recall"] for r in narrow) / len(narrow), 4) if narrow else None
            ),
            "worst": min((r[name]["recall"] for r in narrow), default=None),
        }
    out["run_all"] = {k: sum(r["run_all"][k] for r in rows) for k in RUNS}
    out["gate_passed"] = all(
        r["union"]["recall"] >= r["static"]["recall"]
        and r["union_listed"]["recall"] >= r["static_listed"]["recall"]
        and not r["dropped_from_static"]
        for r in rows
    )
    return out


def save(out: Path, name: str, head: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge one repository's rows into the results file; its summary."""
    results = json.loads(out.read_text()) if out.is_file() else {}
    results[name] = {"head": head, "summary": summarise(rows), "commits": rows}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2) + "\n")
    summary: dict[str, Any] = results[name]["summary"]
    return summary


def main() -> int:
    """Evaluate one repository and merge its rows into the results file; 1 if the gate fails."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--python", required=True)
    parser.add_argument("--src", default="src", help="Directory of the code under test")
    parser.add_argument("-n", type=int, default=15, help="Commits with ground truth wanted")
    parser.add_argument(
        "--skip", type=int, default=0, help="Commits with ground truth to pass over"
    )
    parser.add_argument("--label", default="", help="Suffix of the results entry, e.g. held-out")
    parser.add_argument("--out", type=Path, default=Path("eval/test_selection/results.json"))
    args = parser.parse_args()
    name = args.repo.resolve().name
    name = f"{name} ({args.label})" if args.label else name
    # the interpreter's path as given: resolving a venv's symlink would leave the venv
    python = os.path.abspath(args.python)
    rows: list[dict[str, Any]] = []
    skipped = 0
    with tempfile.TemporaryDirectory(prefix="axiom-select-") as tmp:
        clone = Path(tmp) / name
        git(Path(tmp), "clone", "-q", str(args.repo.resolve()), str(clone))
        head = git(clone, "rev-parse", "HEAD").strip()
        log = git(clone, "log", "--no-merges", "--format=%H", "--", f"{args.src}/*.py")
        for commit in log.split():
            if len(rows) >= args.n:
                break
            # only commits that edit a function's lines give a fault to inject
            diff = git(clone, "show", "--format=", "--function-context", commit, "--", args.src)
            if not re.search(r"^[ +-]\s*(async )?def ", diff, re.MULTILINE):
                continue
            try:
                row = evaluate(clone, commit, python, args.src)
            except (subprocess.CalledProcessError, SyntaxError) as exc:
                print(f"{commit[:10]} skipped: {exc}", file=sys.stderr)
                continue
            if row is not None and skipped < args.skip:
                skipped += 1
            elif row is not None:
                rows.append(row)
                summary = save(args.out, name, head, rows)
                print(
                    f"{row['commit']} affected={row['affected']:4d} "
                    + " ".join(
                        f"{k}={row[k]['recall']:.2f}/{row[k]['selected']:.2f}" for k in SELECTORS
                    ),
                    flush=True,
                )
    if not rows:
        print("no commit gave ground truth", file=sys.stderr)
        return 1
    print(json.dumps(summary, indent=2))
    return 0 if summary["gate_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
