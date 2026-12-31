# One table of every AXIOM accuracy metric: value, 95% interval, target, pass/fail, source.
"""Reads the result file of each benchmark (cached; expensive ones are never re-run here) and
writes eval/SUMMARY.md and eval/summary.json. `eval/GAPS.md`, the hand-written backlog, is
appended to the summary.

    python scripts/eval_all.py [--run corpus callgraph] [--ref cve=BRANCH ...]

`--run` refreshes the two cheap benchmarks first. `--ref name=REF` reads a benchmark that has
not merged yet from that git ref. The others are produced by eval_dead_code.py, eval_clones.py,
eval_cve_rules.py, eval_llm_patch.py, eval_test_selection.py, eval_embed.py and train_gnn.py.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from evalcommon import CACHE, ROOT, ci, git, proportion, write_result  # noqa: E402

CORE, AI, CVE_TARGET = 0.95, 0.95, 0.85
SOURCES = {
    "corpus": "eval/corpus_results/results.json",
    "callgraph": "eval/callgraph/results.json",
    "test_selection": "eval/test_selection/results.json",
    "dead_code": "eval/dead_code/results.json",
    "clones": "eval/clones/results.json",
    "embed": "eval/embed/results.json",
    "similar_edges": "eval/embed/thresholds.json",
    "llm_patch": "eval/llm_patch/results.json",
    "gnn": "eval/cve/manifest.json",
    "cve_rules": "eval/cve_rules/results.json",
}
Loaded = tuple[dict[str, Any], str, str]  # payload, source label, date
Row = dict[str, Any]


def load(name: str, ref: str | None, root: Path = ROOT) -> Loaded | None:
    """A benchmark's result file from the tree, or from `ref`; None when it does not exist."""
    path = SOURCES[name]
    try:
        if ref:
            data = json.loads(git("show", f"{ref}:{path}", cwd=root))
        else:
            data = json.loads((root / path).read_text(encoding="utf-8"))
    except (OSError, subprocess.CalledProcessError):
        return None
    date = data.get("date", "")
    if not date:
        try:
            date = git("log", "-1", "--format=%cs", ref or "HEAD", "--", path, cwd=root)
        except (OSError, subprocess.CalledProcessError):
            date = ""
    return data, f"{path}{f' @ {ref} (unmerged)' if ref else ''}", date


def row(
    group: str, metric: str, value: float | None, target: float | None, *,
    lo: float | None = None, hi: float | None = None, n: int | None = None, note: str = "",
) -> Row:  # fmt: skip
    """One table line; `status` follows from the point estimate."""
    if value is None:
        status = "NOT MEASURED"
    elif target is None:
        status = "info"
    else:
        status = "PASS" if value >= target else "FAIL"
    return {"group": group, "metric": metric, "value": value, "lo": lo, "hi": hi, "n": n,
            "target": target, "status": status, "note": note}  # fmt: skip


def prop(group: str, metric: str, p: dict[str, Any], target: float | None, note: str = "") -> Row:
    """A row from an evalcommon.proportion dict."""
    measured = p["value"] is not None
    return row(group, metric, p["value"], target, lo=p["lo"] if measured else None,
               hi=p["hi"] if measured else None, n=p["n"], note=note)  # fmt: skip


def corpus_rows(d: dict[str, Any]) -> list[Row]:
    repos = d["repos"]
    vuln = [r for n, r in repos.items() if n not in d["clean"]]
    found = sum(r["findings"] for r in vuln)
    return [
        prop("core", "vulnerability precision (corpus)",
             proportion(found - sum(len(r["false_positives"]) for r in vuln), found), CORE),
        prop("core", "vulnerability recall (corpus)",
             proportion(sum(r["matched"] for r in vuln), sum(r["expected"] for r in vuln)), CORE,
             "labelled apps also used to develop the rules; see the CVE rows"),
        row("core", "security findings on clean repos",
            float(sum(r["findings"] for n, r in repos.items() if n in d["clean"])), None),
    ]  # fmt: skip


def callgraph_rows(d: dict[str, Any]) -> list[Row]:
    out = []
    for kind, label in (("exact", "exact CALLS"), ("default", "default CALLS"), ("ref", "REF")):
        tp = found = truth = 0.0
        for repo in d["repos"].values():
            r = repo[kind]
            tp, found = tp + r["tp"], found + r["edges"]
            truth += r["tp"] / r["recall"] if r["recall"] else 0.0
        out.append(prop("core", f"call graph {label} precision", proportion(int(tp), int(found)), CORE,
                        "vs jedi on axiom, click, requests"))  # fmt: skip
        if kind != "exact":
            out.append(prop("core", f"call graph {label} recall",
                            proportion(int(tp), round(truth)), CORE, "vs jedi"))  # fmt: skip
    return out


def selection_rows(d: dict[str, Any]) -> list[Row]:
    out = []
    repos = [v for k, v in d.items() if isinstance(v, dict) and "commits" in v]
    for key, label in (
        ("static", "static, fail-safe"),
        ("union", "coverage+static, fail-safe"),
        ("union_listed", "coverage+static, listed only"),
    ):
        recalls = [c[key]["recall"] for r in repos for c in r["commits"] if key in c]
        picked = [c[key]["selected"] for r in repos for c in r["commits"] if key in c]
        if not recalls:
            continue
        mean = sum(recalls) / len(recalls)
        lo, hi = mean_ci(recalls)
        out.append(row("core", f"test selection recall ({label})", mean, CORE, lo=lo, hi=hi,
                       n=len(recalls),
                       note=f"selects {sum(picked) / len(picked):.0%} of the suite"))  # fmt: skip
    return out


def mean_ci(values: list[float], rounds: int = 4000) -> tuple[float, float]:
    """Bootstrap 95% interval of a mean; Wilson when every value is 0 or every value is 1."""
    if set(values) in ({0.0}, {1.0}):
        return ci(int(sum(values)), len(values))
    import numpy as np

    v = np.array(values)
    means = v[np.random.default_rng(0).integers(len(v), size=(rounds, len(v)))].mean(axis=1)
    lo, hi = np.quantile(means, [0.025, 0.975])
    return float(lo), float(hi)


def dead_rows(d: dict[str, Any]) -> list[Row]:
    out = []
    snap = d["snapshot"]
    for band in ("high", "medium", "low"):
        b = snap[band]
        strict = b["precision_strict"]["value"]
        note = f"{b['flagged']} flagged, {b['ambiguous']} ambiguous"
        if strict is not None:
            note += f"; {strict:.2f} if ambiguous counts as wrong"
        out.append(prop("core", f"dead code precision, {band}", b["precision"], CORE, note))
    out.append(prop("core", "dead code recall, pinned repos (all bands)", snap["all"]["recall"],
                    CORE, "click, requests, flask: coverage + reference oracle"))  # fmt: skip
    past = d["history"]
    out.append(prop("core", "dead code recall, deletions in git history", past["all"]["any"], CORE,
                    "all bands"))  # fmt: skip
    out.append(prop("core", "dead code recall, history, high+medium", past["all"]["high_medium"],
                    CORE))  # fmt: skip
    out.append(prop("core", "dead code recall, history, held-out repos", past["held_out"]["any"],
                    CORE))  # fmt: skip
    files = [ran for r in d["repos"].values() for ran in r["dead_files"].values()]
    out.append(prop("core", "dead files precision (never executed)",
                    proportion(sum(not x for x in files), len(files)), CORE))  # fmt: skip
    return out


def clone_rows(d: dict[str, Any]) -> list[Row]:
    out = [prop("core", "clone precision (reported pairs)", d["precision"], CORE)]
    for name, s in d["strata"].items():
        out.append(prop("core", f"clone precision, {name}", s["precision"], CORE,
                        f"{s['reported']} pairs reported"))  # fmt: skip
    out.append(prop("core", "clone recall (all pairs, tokenize oracle)", d["recall"], CORE))
    out.append(prop("core", "clone recall, type 1/2", d["recall_type12"], CORE))
    out.append(prop("core", "clone recall, type 3 (J >= 0.85)", d["recall_type3"], CORE))
    if d.get("recall_jscpd"):
        out.append(prop("core", "clone recall vs jscpd", d["recall_jscpd"], CORE,
                        "independent detector"))  # fmt: skip
    else:
        out.append(row("core", "clone recall vs jscpd", None, CORE))
    return out


def embed_rows(d: dict[str, Any]) -> list[Row]:
    name = "qwen3-embedding:0.6b"
    best = d["modes"]["source"][name]["all"]
    lo, hi = best["mrr10_ci95"]
    note = f"{name}; docstring-as-query proxy"
    return [
        prop("ai", "code search R@10", proportion(round(best["r10"] * best["pairs"]), best["pairs"]),
             AI, note),
        row("ai", "code search MRR@10", best["mrr10"], AI, lo=lo, hi=hi, n=best["pairs"],
            note=note),
    ]  # fmt: skip


def similar_rows(d: dict[str, Any]) -> list[Row]:
    best = d["source"]["qwen3-embedding:0.6b"]
    note = (f"qwen3 at {best['threshold']}; truth = AXIOM's own clone groups ({d['positives']} "
            "pairs), so not an independent oracle")  # fmt: skip
    return [
        row("ai", "embedding SIMILAR edges precision", best["precision"], AI, n=best["edges"],
            note=note),
        row("ai", "embedding SIMILAR edges recall", best["recall"], AI, n=d["positives"],
            note=note),
    ]  # fmt: skip


def llm_rows(d: dict[str, Any]) -> list[Row]:
    return [
        prop("ai", "LLM patch verified acceptance", d["verified"], AI,
             f"{d['model']}: compiles, finding gone, property check passed; "
             f"{d['findings'] - d['verified']['n']} of {d['findings']} findings are outside any "
             "function and cannot be sent"),
        prop("ai", "LLM patch gated (compiles, finding gone, nothing new)", d["gated"], AI,
             "not behaviour-checked"),
        prop("ai", "LLM answers within the product's 120 s limit", d["within_product_timeout"],
             None, "depends on hardware and load"),
    ]  # fmt: skip


def gnn_rows(d: dict[str, Any]) -> list[Row]:
    res = d["results"]
    out = []
    for name, label in (("gnn", "GNN"), ("logreg+nbrs", "logistic regression")):
        r = res["test"][name]
        interval = res.get("test_ci95", res.get("ci95", {})).get(name, {})
        lo, hi = interval.get("roc_auc", (None, None))
        out.append(row("ai", f"{label} ROC-AUC, CVE functions", r["roc_auc"], AI, lo=lo, hi=hi,
                       note="held-out repos"))  # fmt: skip
    return out


def cve_rows(d: dict[str, Any]) -> list[Row]:
    roc, pr, cwe = d["roc_auc"], d["pr_auc"], d["cwe_detection"]
    n = d["snapshots"]
    out = [
        row("cve", "rule risk ROC-AUC, CVE functions", roc["value"], CVE_TARGET, lo=roc["lo"],
            hi=roc["hi"], n=n, note="published function-level detectors: about 0.7-0.8"),
        row("cve", "rule risk PR-AUC, CVE functions", pr["value"], None, lo=pr["lo"], hi=pr["hi"],
            n=n, note=f"base rate {d['base_rate']:.4f}"),
        prop("cve", "rule gate (risk >= 0.7) recall", d["gate_recall"], None),
        prop("cve", "CVE function detected, covered CWE classes", cwe, CVE_TARGET,
             f"{cwe['snapshots_without_covered_cwe']} of {n} snapshots have no covered CWE"),
    ]  # fmt: skip
    out += [prop("cve", f"  detected: {c}", p, CVE_TARGET) for c, p in cwe["by_class"].items()]
    return out


BUILDERS = {
    "corpus": corpus_rows, "callgraph": callgraph_rows, "test_selection": selection_rows,
    "dead_code": dead_rows, "clones": clone_rows, "embed": embed_rows, "similar_edges": similar_rows, "llm_patch": llm_rows,
    "gnn": gnn_rows, "cve_rules": cve_rows,
}  # fmt: skip


def assemble(loaded: dict[str, Loaded | None]) -> list[Row]:
    """Every row of every benchmark; a missing one yields a single NOT MEASURED line."""
    rows: list[Row] = []
    for name, build in BUILDERS.items():
        got = loaded.get(name)
        if got is None:
            rows.append(row("-", name, None, None, note=f"no {SOURCES[name]} here"))
            continue
        data, source, date = got
        rows += [{**r, "source": source, "date": date} for r in build(data)]
    return rows


def render(rows: list[Row]) -> str:
    """The Markdown table."""

    def num(x: float | None) -> str:
        return "-" if x is None else f"{x:.0f}" if x > 1 else f"{x:.3f}"

    lines = [
        "| Group | Metric | Value | 95% CI | n | Target | Status | Source (date) | Note |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        span = "-" if r["lo"] is None else f"{r['lo']:.3f}-{r['hi']:.3f}"
        source = f"{r['source']} ({r['date']})" if r.get("source") else "-"
        lines.append(
            f"| {r['group']} | {r['metric']} | {num(r['value'])} | {span} | "
            f"{'-' if r['n'] is None else r['n']} | "
            f"{'-' if r['target'] is None else r['target']} | {r['status']} | {source} | "
            f"{r['note']} |"
        )
    return "\n".join(lines) + "\n"


def run_corpus() -> None:
    """Refresh the vulnerability benchmark (eval_corpus itself is unchanged)."""
    import yaml

    out = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "eval_corpus.py"), "--json", "--cache", str(CACHE)],
        capture_output=True, text=True, cwd=ROOT,
    )  # fmt: skip
    data = json.loads(out.stdout)
    spec = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    data["clean"] = [n for n, r in spec.items() if r.get("clean")]
    write_result(ROOT / SOURCES["corpus"], data)


def run_callgraph() -> None:
    """Refresh the call-graph benchmark."""
    import yaml
    from eval_callgraph import EXTERNAL, measure
    from eval_corpus import checkout

    specs = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    repos = {"axiom": ROOT} | {n: checkout(n, specs[n], CACHE) for n in EXTERNAL}
    out = {}
    for name, path in repos.items():
        result, sites, errors = measure(path.resolve())
        out[name] = {
            kind: {"edges": n, "tp": tp, "precision": p, "recall": r}
            for kind, (n, tp, p, r) in result.items()
        } | {"jedi_sites": sites, "jedi_errors": errors}
    write_result(ROOT / SOURCES["callgraph"], {"repos": out})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--run", nargs="*", choices=("corpus", "callgraph"), default=[])
    ap.add_argument("--ref", action="append", default=[], metavar="NAME=REF")
    a = ap.parse_args(argv)
    refs = dict(x.split("=", 1) for x in a.ref)
    if unknown := set(refs) - set(SOURCES):
        ap.error(f"unknown benchmark {sorted(unknown)}")
    for name in a.run:
        {"corpus": run_corpus, "callgraph": run_callgraph}[name]()
    rows = assemble({n: load(n, refs.get(n)) for n in SOURCES})
    gaps = ROOT / "eval" / "GAPS.md"
    text = (
        "<!-- Generated by scripts/eval_all.py; edit eval/GAPS.md for the backlog. -->\n"
        "# AXIOM accuracy\n\nPass/fail compares the point estimate with the target.\n\n"
        + render(rows)
        + (f"\n{gaps.read_text(encoding='utf-8')}" if gaps.exists() else "")
    )
    (ROOT / "eval" / "SUMMARY.md").write_text(text, encoding="utf-8")
    (ROOT / "eval" / "summary.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    print(render(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
