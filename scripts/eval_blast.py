"""Blast radius against injected faults: break a function, see which callers fail with it.

Protocol: eval/blast/PROTOCOL.md. Usage:
  python scripts/eval_blast.py REPO_DIR --python VENV_PYTHON --tests DIR [--name N] [--out F]
With --recorded, half of the test files are recorded as `axiom record` does, and the faults are
injected only under the other half.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from axiom.cli import is_test_path
from axiom.services import recorded_calls
from axiom.services.ast_service import ParsedFunction, collect_source_files, get_parser
from axiom.services.gnn_service import get_gnn
from axiom.services.predict_service import get_predictor

HERE = Path(__file__).resolve().parents[1] / "eval" / "blast"
TARGETS, TESTS_PER_TARGET, SEED, JOBS = 60, 12, 20270101, 6
TEST_TIMEOUT = 120
ROUNDS = 12  # most runs per target, each failing at a call that the earlier ones let pass


def run_pytest(
    a: argparse.Namespace,
    out: Path,
    tests: list[str],
    target: str = "",
    tried: Iterable[str] = (),
) -> Any:
    """One pytest process with the plugin; its JSON, or None when it wrote none."""
    env = {
        **os.environ, "PYTHONPATH": str(HERE), "BLAST_ROOT": str(a.repo), "BLAST_OUT": str(out),
        "BLAST_TARGET": target, "BLAST_TRIED": json.dumps(sorted(tried)), "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(out.parent),
    }  # fmt: skip
    cmd = [
        str(a.python),
        "-m",
        "pytest",
        "-q",
        "-o",
        f"cache_dir={out.parent}",
        "-p",
        "no:randomly",
    ]
    cmd += ["-p", "fault_plugin", "--continue-on-collection-errors", *a.pytest_arg, *tests]
    limit = TEST_TIMEOUT if target else 900
    try:
        done = subprocess.run(
            cmd,
            cwd=a.repo,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=limit,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    if not out.exists():
        print((done.stdout + done.stderr)[-1500:], file=sys.stderr)
        return None
    return json.loads(out.read_text(encoding="utf-8"))


def break_target(a: argparse.Namespace, tmp: Path, tests: list[str], target: str) -> Any:
    """What fails with `target`, tried under every caller that these tests put above it.

    A failure ends its test, so callers that would have come later never had their turn. Each
    further round lets the calls pass that are already tried and fails at the first new one.
    None if a run timed out.
    """
    total: dict[str, Any] = {"hits": 0, "broke": [], "tried": [], "rounds": 0, "open": True}
    for i in range(ROUNDS):
        got = run_pytest(a, tmp / f"{i}.json", tests, target, total["tried"])
        if got is None:
            return None
        new = set(got["tried"]) - set(total["tried"])
        for key in ("broke", "tried"):
            total[key] = sorted({*total[key], *got[key]})
        total["hits"] += got["hits"]
        total["rounds"] += 1
        if not new:  # nothing above the target is left untried
            total["open"] = False
            break
    return total


class Names:
    """Maps "<path>:<line>" of a code object to the innermost AXIOM function holding that line."""

    def __init__(self, functions: list[ParsedFunction], root: Path) -> None:
        self.at: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
        for f in functions:
            rel = os.path.relpath(f.file_path, root)
            self.at[rel].append((f.decorator_line or f.start_line, f.end_line, f.id))
        for rows in self.at.values():
            rows.sort()

    def __call__(self, name: str) -> str | None:
        rel, _, line = name.rpartition(":")
        rows, n = self.at.get(rel, []), int(line)
        for start, end, fid in reversed(rows[: bisect_right(rows, (n, 1 << 60, ""))]):
            if start <= n <= end:
                return fid
        return None


def recorded_half(ran: dict[str, list[str]]) -> set[str]:
    """Every second test file, in an order drawn with the seed."""
    files = sorted({test.split("::")[0] for test in ran})
    random.Random(SEED).shuffle(files)
    return set(files[::2])


def record(a: argparse.Namespace, files: set[str]) -> list[dict[str, Any]]:
    """What `axiom record` sees while the tests in `files` run."""
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [str(a.python), "-m", "pytest", "-q", "-o", f"cache_dir={tmp}", "-p", "no:randomly"]
        cmd += ["--continue-on-collection-errors", *a.pytest_arg, *sorted(files)]
        return recorded_calls.run(a.repo, cmd)


def name_match(functions: list[ParsedFunction], target: ParsedFunction) -> set[str]:
    """Baseline, what a text search gives: callers by bare name, followed transitively."""
    callers: dict[str, list[ParsedFunction]] = defaultdict(list)
    for f in functions:
        for call in set(f.calls):
            callers[call.rsplit(".", 1)[-1]].append(f)
    seen, todo = {target.id}, [target]
    while todo:
        for f in callers[todo.pop().function_name]:
            if f.id not in seen:
                seen.add(f.id)
                todo.append(f)
    return seen - {target.id}


def interval(rows: list[tuple[int, int]]) -> list[float]:
    """Pooled ratio with a 95% bootstrap interval over targets (one target's callers correlate)."""
    total = sum(n for _, n in rows)
    if not total:
        return []
    rng = random.Random(SEED)
    boot = []
    for _ in range(2000):
        pick = rng.choices(rows, k=len(rows))
        if d := sum(n for _, n in pick):
            boot.append(sum(k for k, _ in pick) / d)
    boot.sort()
    lo, hi = boot[int(0.025 * len(boot))], boot[int(0.975 * len(boot)) - 1]
    return [round(x, 3) for x in (sum(k for k, _ in rows) / total, lo, hi)]


def evaluate(a: argparse.Namespace) -> dict[str, Any]:
    """Run the protocol on one repository."""
    parser = get_parser()
    functions: list[ParsedFunction] = []
    for path in collect_source_files(str(a.repo)):
        if path.endswith(".py"):
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            functions += parser.parse_file(path, text)
    graph = get_gnn().build_graph(functions, is_test=is_test_path)
    by_id = {f.id: f for f in functions}
    prod = {f.id for f in functions if not is_test_path(os.path.relpath(f.file_path, a.repo))}
    names = Names(functions, a.repo)
    saved = json.loads(a.truth.read_text("utf-8")) if a.truth and a.truth.exists() else None
    with tempfile.TemporaryDirectory() as tmp:
        ran = saved["ran"] if saved else run_pytest(a, Path(tmp) / "record.json", [a.tests])
        if not ran:
            raise SystemExit("recording run failed")
        half = recorded_half(ran) if a.recorded else set()
        raws = (saved["calls"] if saved else record(a, half)) if half else []
        by_code: dict[str, list[str]] = defaultdict(list)
        for test, codes in ran.items():
            if test.split("::")[0] in half:
                continue
            for code in codes:
                by_code[code].append(test)
        # a code object is a target if it is the function itself, not a lambda or class body in it
        starts = {
            f"{os.path.relpath(f.file_path, a.repo)}:{f.decorator_line or f.start_line}": f.id
            for f in functions
            if f.id in prod
        }
        pool = sorted(code for code in by_code if code in starts)
        rng = random.Random(SEED)
        targets = rng.sample(pool, min(TARGETS, len(pool)))
        chosen = {
            t: sorted(rng.sample(sorted(by_code[t]), min(TESTS_PER_TARGET, len(by_code[t]))))
            for t in targets
        }

        def fault(job: tuple[int, str]) -> Any:
            i, target = job
            folder = Path(tmp) / str(i)
            folder.mkdir()
            return break_target(a, folder, chosen[target], target)

        if saved:
            faults = [saved["faults"][t] for t in targets]
        else:
            with ThreadPoolExecutor(JOBS) as threads:
                faults = list(threads.map(fault, enumerate(targets)))
    if a.truth and not saved:
        truth = {"ran": ran, "faults": dict(zip(targets, faults, strict=True)), "calls": raws}
        a.truth.write_text(json.dumps(truth), encoding="utf-8")
    observed = None
    if raws:
        text = recorded_calls.merge(raws, functions, str(a.repo))
        observed = recorded_calls.match(text.encode(), functions, str(a.repo))

    def listed(fid: str) -> list[str]:
        found = get_predictor().predict_blast_radius(graph, fid, top_k=10**6)
        return [r["function_id"] for r in found if r["function_id"] in prod]

    rows = []
    for target, got in zip(targets, faults, strict=True):
        fid = starts[target]
        if not got or not got["hits"]:
            rows.append({"target": target, "skipped": "timeout" if not got else "not hit"})
            continue
        broke = ({names(c) for c in got["broke"]} & prod) - {fid}
        ran_here = ({names(c) for t in chosen[target] for c in ran[t]} & prod) | broke
        graph.observed = None
        static = {"axiom_static": set(listed(fid))} if observed else {}
        graph.observed = observed
        ranked = listed(fid)
        said = {
            **static,
            "axiom": set(ranked),
            "axiom_top10": set(ranked[:10]),
            "name_match": name_match(functions, by_id[fid]) & prod,
        }
        label = {
            i: f"{os.path.relpath(by_id[i].file_path, a.repo)}:{by_id[i].qualified_name}"
            for i in broke | (said["axiom"] & ran_here)
        }
        rows.append(
            {
                "target": f"{target} {by_id[fid].qualified_name}",
                "broke": len(broke),
                "open": got["open"],
                **{k: [len(v & broke), len(v & ran_here)] for k, v in said.items()},
                "missed": sorted(label[i] for i in broke - said["axiom"]),
                "extra": sorted(label[i] for i in (said["axiom"] & ran_here) - broke)[:20],
            }
        )
    return {
        "repo": a.name,
        "functions": len(prod),
        "tests": len(ran),
        **summarise(rows),
        "rows": rows,
    }


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Recall and precision of each method over the targets that were measured."""
    ok = [r for r in rows if "skipped" not in r]
    out: dict[str, Any] = {
        "targets": len(ok),
        "skipped": len(rows) - len(ok),
        "broken_callers": sum(r["broke"] for r in ok),
        "not_all_tried": sum(r.get("open", False) for r in ok),  # stopped after ROUNDS
    }
    for m in ("axiom", "axiom_static", "axiom_top10", "name_match"):
        if any(m not in r for r in ok):
            continue
        out[m] = {
            "recall": interval([(r[m][0], r["broke"]) for r in ok]),
            "precision": interval([(r[m][0], r[m][1]) for r in ok]),
        }
    return out


def main() -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("repo", type=lambda p: Path(p).resolve())
    ap.add_argument("--python", required=True, type=lambda p: Path(p).expanduser().absolute())
    ap.add_argument("--tests", required=True)
    ap.add_argument("--name", default="")
    ap.add_argument("--pytest-arg", action="append", default=[], help="e.g. -n0 (no xdist)")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--recorded", action="store_true", help="measure with recorded calls")
    ap.add_argument("--truth", type=Path, help="recorded runs: reused if the file exists")
    a = ap.parse_args()
    a.name = a.name or a.repo.name
    result = evaluate(a)
    if a.out:
        a.out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
