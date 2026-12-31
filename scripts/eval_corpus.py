#!/usr/bin/env python3
"""Benchmark `axiom check` on pinned public repos (eval/corpus.yaml): recall on vulnerable apps, noise on clean ones.

Usage: python scripts/eval_corpus.py [--cache DIR] [--only NAME ...] [--json] [--min-recall 0.8]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WINDOW = 15  # a finding covers its function span +- this many lines

# AXIOM signal / patch pattern -> corpus vulnerability class (unmapped ones are not security findings)
CLASS_OF = {
    "sql_format": "sql_injection", "sql_concat": "sql_injection", "sql_injection": "sql_injection",
    "nosql_injection": "nosql_injection",
    "os_system": "command_injection", "shell_true": "command_injection", "shell_c": "command_injection",
    "js_child_process": "command_injection", "c_system": "command_injection",
    "java_exec": "command_injection", "go_exec_command": "command_injection",
    "rust_command": "command_injection", "command_injection": "command_injection",
    "eval_call": "code_injection", "exec_call": "code_injection",
    "js_dynamic_code": "code_injection", "unsafe_eval": "code_injection",
    "pickle_load": "deserialization", "yaml_unsafe_load": "deserialization",
    "js_deserialize": "deserialization", "java_deserialize": "deserialization",
    "deserialization": "deserialization",
    "path_traversal": "path_traversal", "file_inclusion": "path_traversal",
    "ssrf": "ssrf", "open_redirect": "open_redirect", "ssti": "ssti", "template_write": "ssti",
    "xss": "xss", "js_inner_html": "xss", "dom_xss": "xss", "xxe": "xxe", "header_injection": "header_injection",
    "hardcoded_secret": "hardcoded_secret", "hardcoded_credentials": "hardcoded_secret",
    "tls_verify_off": "verify_disabled",
    "path_prefix_check": "path_traversal", "archive_slip": "path_traversal",
    "tar_extractall": "path_traversal", "unsafe_model_load": "deserialization",
    "expr_eval": "code_injection", "xml_entities": "xxe",
}  # fmt: skip


def classes_of(finding: dict[str, Any]) -> set[str]:
    """Vulnerability classes a finding claims (from its signals and verified-patch patterns)."""
    names = [*finding.get("signals", []), *(p["pattern"] for p in finding.get("patches", []))]
    return {CLASS_OF[n] for n in names if n in CLASS_OF}


def covers(finding: dict[str, Any], item: dict[str, Any]) -> bool:
    """True when `finding` reports `item`'s class in the same file within the line window."""
    lo, hi = finding["line"], max(finding.get("end_line") or 0, finding["line"])
    return (
        finding["file"] == item["file"]
        and item["class"] in classes_of(finding)
        and lo - WINDOW <= item["line"] <= hi + WINDOW
    )


def score_repo(
    findings: list[dict[str, Any]], expected: list[dict[str, Any]], min_risk: float, gate: float
) -> dict[str, Any]:
    """Match findings to expected items; precision/recall plus misses, false positives, gate hits."""
    eps = 1e-9
    sec = [f for f in findings if f["risk"] >= min_risk - eps and classes_of(f)]
    hit = [i for i in expected if any(covers(f, i) for f in sec)]
    tp = [f for f in sec if any(covers(f, i) for i in expected)]
    return {
        "findings": len(sec),
        "gate_findings": sum(1 for f in findings if f["risk"] >= gate - eps),
        "expected": len(expected),
        "matched": len(hit),
        "precision": len(tp) / len(sec) if sec else 1.0,
        "recall": len(hit) / len(expected) if expected else 1.0,
        "misses": [i for i in expected if i not in hit],
        "false_positives": [f for f in sec if f not in tp],
    }


def verdict(
    repos: dict[str, dict[str, Any]],
    results: dict[str, dict[str, Any]],
    min_recall: float,
    max_gate: int,
    max_total: int,
) -> list[str]:
    """Human-readable reasons the run fails (empty list means pass)."""
    out: list[str] = []
    exp = sum(r["expected"] for r in results.values())
    got = sum(r["matched"] for r in results.values())
    if exp and got / exp < min_recall:
        out.append(f"recall {got / exp:.2f} < {min_recall}")
    for name, r in results.items():
        if not repos[name].get("clean"):
            continue
        if r["gate_findings"] > max_gate:
            out.append(f"{name}: {r['gate_findings']} findings at the gate (max {max_gate})")
        if r["findings"] > max_total:
            out.append(f"{name}: {r['findings']} security findings (max {max_total})")
    return out


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def checkout(name: str, spec: dict[str, Any], cache: Path) -> Path:
    """Clone (or fetch) the repo into the cache and check out the pinned commit."""
    dest = cache / name
    if not dest.exists():
        cache.mkdir(parents=True, exist_ok=True)
        _git("clone", "-q", spec["url"], str(dest))
    try:
        if _git("rev-parse", "HEAD", cwd=dest) == spec["commit"]:
            return dest
    except subprocess.CalledProcessError:
        pass
    try:
        _git("cat-file", "-e", spec["commit"] + "^{commit}", cwd=dest)
    except subprocess.CalledProcessError:
        _git("fetch", "-q", "origin", spec["commit"], cwd=dest)
    _git("checkout", "-q", "--detach", spec["commit"], cwd=dest)
    return dest


def run_check(path: Path, min_risk: float) -> list[dict[str, Any]]:
    """`axiom check --format json` (exit 1 just means findings were reported)."""
    p = subprocess.run(
        [sys.executable, "-m", "axiom.cli", "check", str(path), "--format", "json",
         "--threshold", str(min_risk)],
        capture_output=True, text=True, cwd=ROOT,
    )  # fmt: skip
    if not p.stdout.strip():
        raise RuntimeError(f"axiom check failed on {path}: {p.stderr[-300:]}")
    return list(json.loads(p.stdout)["findings"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--corpus", type=Path, default=ROOT / "eval" / "corpus.yaml")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "axiom-eval")
    ap.add_argument("--only", nargs="*", default=[], help="repo names to run")
    ap.add_argument("--min-risk", type=float, default=0.5, help="findings below this are ignored")
    ap.add_argument("--threshold", type=float, default=0.7, help="the CI gate")
    ap.add_argument("--min-recall", type=float, default=0.8)
    ap.add_argument("--json", action="store_true", help="machine-readable report on stdout")
    a = ap.parse_args(argv)

    spec = yaml.safe_load(a.corpus.read_text(encoding="utf-8"))
    repos: dict[str, dict[str, Any]] = {
        k: v for k, v in spec["repos"].items() if not a.only or k in a.only
    }
    results: dict[str, dict[str, Any]] = {}
    for name, r in repos.items():
        path = checkout(name, r, a.cache)
        results[name] = score_repo(
            run_check(path, a.min_risk), r.get("expected", []), a.min_risk, a.threshold
        )
    failures = verdict(
        repos, results, a.min_recall, spec["clean"]["max_gate"], spec["clean"]["max_total"]
    )
    vuln = [r for n, r in results.items() if not repos[n].get("clean")]
    tot_exp, tot_hit = sum(r["expected"] for r in vuln), sum(r["matched"] for r in vuln)
    tot_f = sum(r["findings"] for r in vuln)
    tot_tp = sum(r["findings"] - len(r["false_positives"]) for r in vuln)
    total = {
        "recall": tot_hit / tot_exp if tot_exp else 1.0,
        "precision": tot_tp / tot_f if tot_f else 1.0,
        "noise": sum(r["findings"] for n, r in results.items() if repos[n].get("clean")),
    }
    if a.json:
        print(json.dumps({"repos": results, "total": total, "failures": failures}, indent=2))
    else:
        print(f"{'repo':22} {'found':>5} {'prec':>5} {'recall':>6} {'gate':>4}")
        for n, r in results.items():
            print(
                f"{n:22} {r['findings']:5} {r['precision']:5.2f} {r['recall']:6.2f} "
                f"{r['gate_findings']:4}"
            )
        print(
            f"{'TOTAL (vulnerable)':22} {tot_f:5} {total['precision']:5.2f} "
            f"{total['recall']:6.2f}   noise on clean repos: {total['noise']}"
        )
        for n, r in results.items():
            for i in r["misses"]:
                print(f"MISS {n}: {i['file']}:{i['line']} {i['class']} ({i.get('note', '')})")
            for f in r["false_positives"]:
                print(
                    f"FP   {n}: {f['file']}:{f['line']} {f['function']} {sorted(classes_of(f))} risk={f['risk']}"
                )
        for msg in failures:
            print(f"FAIL {msg}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
