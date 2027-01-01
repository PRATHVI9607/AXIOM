# One table of every AXIOM accuracy metric: value, 95% interval, target, pass/fail, source.
"""Reads the result file of each benchmark (cached; expensive ones are never re-run here) and
writes eval/SUMMARY.md and eval/summary.json. `eval/GAPS.md`, the hand-written backlog, is
appended to the summary.

    python scripts/eval_all.py [--run corpus callgraph]   # --run refreshes the cheap two first
    python scripts/eval_all.py --check                    # fail if the tracked summary is stale

PASS needs at least 30 cases and a 95% interval wholly at or above the target. The other
benchmarks are produced by eval_dead_code.py, eval_clones.py, eval_cve_rules.py,
eval_llm_patch.py, eval_test_selection.py, train_fusion.py and eval_semantic_clones.py. The
same run rewrites the "Measured accuracy" table in README.md.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from evalcommon import CACHE, ROOT, clustered, git, proportion, write_result  # noqa: E402

CORE, AI, CVE_TARGET = 0.90, 0.90, 0.85  # CVE: the weak area
BLAST_TARGET = 0.85  # eval/blast/PROTOCOL.md
GOAL = 0.93  # stretch goal of the core and AI metrics
MIN_N = 30
SOURCES = {
    "corpus": "eval/corpus_results/results.json",
    "callgraph": "eval/callgraph/results.json",
    "callgraph_js": "eval/callgraph/results_js.json",
    "blast": "eval/blast/results.json",
    "test_selection": "eval/test_selection/results.json",
    "dead_code": "eval/dead_code/results.json",
    "orphans": "eval/orphans/results.json",
    "clones": "eval/clones/results.json",
    "embed": "eval/embed/results.json",
    "llm_patch": "eval/llm_patch/results.json",
    "gnn": "eval/cve/manifest.json",
    "cve_rules": "eval/cve_rules/results.json",
    "fusion": "eval/cve/fusion.json",
    "semantic_clones": "eval/clones/SEMANTIC.md",
}
Loaded = tuple[dict[str, Any], str, str]  # payload, source label, date
Row = dict[str, Any]


def load(name: str, root: Path = ROOT) -> Loaded | None:
    """A benchmark's result file; None when it does not exist."""
    path = SOURCES[name]
    try:
        text = (root / path).read_text(encoding="utf-8")
        data = {"text": text} if path.endswith(".md") else json.loads(text)
    except OSError:
        return None
    date = data.get("date", "")
    if not date:
        try:
            if git("rev-parse", "--is-shallow-repository", cwd=root) == "true":
                raise RuntimeError(
                    f"{path} has no date and a shallow clone would date it by the checkout; "
                    "clone with full history (actions/checkout fetch-depth: 0)"
                )
            date = git("log", "-1", "--format=%cs", "--", path, cwd=root)
        except (OSError, subprocess.CalledProcessError):
            date = ""
    return data, path, date


def row(
    group: str, metric: str, value: float | None, target: float | None, *,
    lo: float | None = None, hi: float | None = None, n: int | None = None, note: str = "",
) -> Row:  # fmt: skip
    """One table line. PASS: n >= MIN_N and the whole interval reaches the target; FAIL: it lies
    below the target; INSUFFICIENT: too few cases, or an interval that straddles the target."""
    if value is None:
        status = "NOT MEASURED"
    elif target is None:
        status = "info"
    elif hi is not None and hi < target:
        status = "FAIL"  # even the best plausible value misses, however few the cases
    elif n is not None and n < MIN_N:
        status = "INSUFFICIENT"
    elif lo is not None and lo >= target:
        status = "PASS"
    elif hi is None and value < target:
        status = "FAIL"
    else:
        status = "INSUFFICIENT"
    goal = None
    if group in ("core", "ai") and target is not None and value is not None:
        met = lo is not None and lo >= GOAL and (n is None or n >= MIN_N)
        goal = "met" if met else "not met"
    return {"group": group, "metric": metric, "value": value, "lo": lo, "hi": hi, "n": n,
            "target": target, "status": status, "goal": goal, "note": note}  # fmt: skip


def prop(group: str, metric: str, p: dict[str, Any], target: float | None, note: str = "") -> Row:
    """A row from an evalcommon.proportion dict."""
    measured = p["value"] is not None
    return row(group, metric, p["value"], target, lo=p["lo"] if measured else None,
               hi=p["hi"] if measured else None, n=p["n"], note=note)  # fmt: skip


def corpus_rows(d: dict[str, Any]) -> list[Row]:
    repos = d["repos"]
    vuln = [r for n, r in repos.items() if n not in d["clean"]]

    def pooled(k: Any, n: Any) -> dict[str, Any]:
        pairs = [(k(r), n(r)) for r in vuln]
        return proportion(sum(a for a, _ in pairs), sum(b for _, b in pairs), pairs)

    return [
        prop("core", "vulnerability precision (corpus)",
             pooled(lambda r: r["findings"] - len(r["false_positives"]), lambda r: r["findings"]),
             CORE, "tuning repos (not held-out)"),
        prop("core", "vulnerability recall (corpus)",
             pooled(lambda r: r["matched"], lambda r: r["expected"]), CORE,
             "tuning repos (not held-out); see the CVE rows"),
        row("core", "security findings on clean repos",
            float(sum(r["findings"] for n, r in repos.items() if n in d["clean"])), None),
    ]  # fmt: skip


def callgraph_rows(d: dict[str, Any]) -> list[Row]:
    out = []
    note = "vs jedi and recorded runs; tuning repos (not held-out)"
    for kind, label in (("exact", "exact CALLS"), ("default", "default CALLS"), ("ref", "REF")):
        per_repo = [r[kind] for r in d["repos"].values()]
        # a recorded run also proves edges jedi cannot follow; without one only jedi judges
        found = [
            (r["proven"], r["edges"]) if "proven" in r else (r["tp"], r.get("judged", r["edges"]))
            for r in per_repo
        ]
        truth = [(r["tp"], round(r["tp"] / r["recall"]) if r["recall"] else 0) for r in per_repo]
        for name, pairs in (("precision", found), ("recall", truth)):
            if kind == "exact" and name == "recall":
                continue
            p = proportion(sum(k for k, _ in pairs), sum(n for _, n in pairs), pairs)
            out.append(prop("core", f"call graph {label} {name}", p, CORE, note))
    return out


def callgraph_js_rows(d: dict[str, Any]) -> list[Row]:
    """JS/TS call edges against the calls seen while each repository's own tests ran."""
    out = []
    for group, label, goal in (("held-out", "immer, fastify (held-out)", CORE),
                               ("dev", "express, koa, commander (tuning repos)", None)):  # fmt: skip
        for key, name in (("precision", "precision (lower bound)"), ("recall", "recall")):
            k, n, lo, hi = d[group][key]
            out.append(row("core", f"JS/TS call graph {name}, {group}", k / n, goal,
                           lo=lo, hi=hi, n=n, note=f"{label}; truth: calls their tests made"))  # fmt: skip
    return out


def blast_rows(d: dict[str, Any]) -> list[Row]:
    """Held-out repositories pooled: callers that broke when their function was made to fail."""
    n, out = d["pooled"]["broken_callers"], []
    for key, label in (("recall", "recall"), ("precision", "observed precision (lower bound)")):
        value, lo, hi = d["pooled"]["axiom"][key]
        base = d["pooled"]["name_match"][key][0]
        note = f"rich, networkx, beets with injected faults; name search: {base:.3f}"
        out.append(row("core", f"blast radius {label}, held-out repos", value, BLAST_TARGET,
                       lo=lo, hi=hi, n=n, note=note))  # fmt: skip
    return out


def selection_rows(d: dict[str, Any]) -> list[Row]:
    """Share of commits for which every affected test was selected (a mean recall would hide
    the commits that miss some)."""
    out = []
    repos = {k: v for k, v in d.items() if isinstance(v, dict) and "commits" in v}
    for key, label in (
        ("static", "static, fail-safe"),
        ("union", "coverage+static, fail-safe"),
        ("union_listed", "coverage+static, listed only"),
    ):
        commits = [
            {"repo": name, "recall": c[key]["recall"], "selected": c[key]["selected"]}
            for name, r in repos.items()
            for c in r["commits"]
            if key in c
        ]
        if not commits:
            continue
        mean = sum(c["recall"] for c in commits) / len(commits)
        picked = sum(c["selected"] for c in commits) / len(commits)
        out.append(prop("core", f"test selection: commits with no missed test ({label})",
                        clustered(commits, lambda c: c["recall"] >= 1.0), CORE,
                        f"mean recall {mean:.3f}; selects {picked:.0%} of the suite"))  # fmt: skip
    return out


def orphan_rows(d: dict[str, Any]) -> list[Row]:
    """Real functions orphaned by pointing every use at a copy, in held-out repositories."""
    out, final, frozen = [], d["rescored"]["final"], d["summary"]
    old, others = d["rescored"]["3.1.0"], frozen["recall"]["vulture"]["value"]
    for band, label, goal in (("low", "any band", CORE), ("high", "high band", None)):
        note = (f"{len(d['repos'])} repos; before the last two fixes "
                f"{frozen['recall'][band]['value']:.3f}, AXIOM 3.1.0 {old['recall'][band]['value']:.3f}, "
                f"vulture {others:.3f}")  # fmt: skip
        out.append(prop("core", f"dead code recall on orphaned functions, {label}",
                        final["recall"][band], goal, note))  # fmt: skip
    wrong, rival = final["live_called_dead"], frozen["live_called_dead"]["vulture"]
    alarms = {b: wrong[b]["k"] for b in ("high", "medium", "low")}
    n = wrong["high"]["n"]
    spared = proportion(n - sum(alarms.values()), n)
    out.append(prop("core", "dead code: functions the tests run that are not called dead", spared,
                    CORE, f"wrong: {alarms['high']} high, {alarms['medium']} medium, "
                          f"{alarms['low']} low; vulture {rival['k']}"))  # fmt: skip
    return out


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
    out.append(prop("core", "dead code recall, coverage snapshots (all bands)", snap["all"]["recall"],
                    CORE, f"{', '.join(d['repos'])}: coverage + reference oracle"))  # fmt: skip
    truths = {
        "unreferenced": ("recall on directly-unreferenced deletions",
                         "truth filtered to names nothing mentions, AXIOM's own signal"),
        "declared": ("recall on declared dead-code removals",
                     "commit message says unused/dead; no reference filter"),
    }  # fmt: skip
    for key, (label, note) in truths.items():
        past = d["history"][key]
        out.append(prop("core", f"dead code {label} (high+medium)", past["all"]["high_medium"],
                        CORE, note))  # fmt: skip
        out.append(prop("core", f"dead code {label} (high+medium), held-out repos",
                        past["held_out"]["high_medium"], CORE, note))  # fmt: skip
        out.append(prop("core", f"dead code {label}, any band", past["all"]["any"], None,
                        "information only: every band is shown as unproven candidates"))  # fmt: skip
    files = [ran for r in d["repos"].values() for ran in r["dead_files"].values()]
    out.append(prop("core", "dead files precision (never executed)",
                    proportion(sum(not x for x in files), len(files)), CORE))  # fmt: skip
    return out


def clone_rows(d: dict[str, Any]) -> list[Row]:
    spec = "the oracle re-implements AXIOM's definition with an independent tokenizer"
    out = [prop("core", "clone spec conformance, precision", d["precision"], CORE, spec)]
    for name, s in d["strata"].items():
        out.append(prop("core", f"clone spec conformance, precision, {name}", s["precision"],
                        CORE, f"{s['reported']} pairs reported"))  # fmt: skip
    for key, label in (("recall", "recall"), ("recall_type12", "recall, type 1/2"),
                       ("recall_type3", "recall, type 3 (J >= 0.85)")):  # fmt: skip
        out.append(prop("core", f"clone spec conformance, {label}", d[key], CORE, spec))
    out.append(prop("core", "clone recall vs jscpd", d["recall_jscpd"], CORE,
                    "independent detector"))  # fmt: skip
    labelled = d.get("labelled")
    if labelled:
        who = f"labelled by {labelled['labelled_by']}"
        for metric in ("precision", "recall"):
            got = prop("core", f"clone {metric}, hand labels", labelled[metric], CORE, who)
            if not labelled.get("blind_human"):
                got |= {"status": "UNREVIEWED (not independent)", "goal": None}
            out.append(got)
    else:
        out.append(row("core", "clone precision/recall, hand labels", None, CORE))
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


def llm_rows(d: dict[str, Any]) -> list[Row]:
    causes = "; ".join(f"{n} {why}" for why, n in sorted(d["not_asked"].items())) or "none"
    return [
        prop("ai", "LLM patch verified, first answer", d["first_verified"], None, d["model"]),
        prop("ai", "LLM patch gates, first answer", d["first_gates"], None, d["model"]),
        prop("ai", "LLM patch verified (gates and benign-input property check)", d["verified"], AI,
             f"{d['model']}; with one repair round; a skipped property check counts as not verified"),
        prop("ai", "LLM patch gates (compiles, finding gone, nothing new)", d["gates"], AI,
             f"{d['model']}; of {d['findings']} findings not sent: {causes}"),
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
                       note="held-out repos; the GNN was removed, a record of its last run"))  # fmt: skip
    return out


def cve_rows(d: dict[str, Any]) -> list[Row]:
    roc, pr, cwe = d["roc_auc"], d["pr_auc"], d["cwe_detection"]
    n = d["snapshots"]
    out = [
        row("cve", "rule risk ROC-AUC, CVE functions", roc["value"], CVE_TARGET, lo=roc["lo"],
            hi=roc["hi"], n=n, note="published function-level detectors: about 0.7-0.8"),
        row("cve", "rule risk PR-AUC, CVE functions", pr["value"], None, lo=pr["lo"], hi=pr["hi"],
            n=n, note=f"base rate {d['base_rate']:.4f}"),
        prop("cve", "rule gate (risk >= 0.7) precision", d["gate_precision"], None,
             "unchanged functions are not proven safe"),
        prop("cve", "rule gate (risk >= 0.7) recall", d["gate_recall"], None),
        prop("cve", "CVE function detected, covered CWE classes", cwe, CVE_TARGET,
             f"{cwe['snapshots_without_covered_cwe']} of {n} snapshots have no covered CWE"),
    ]  # fmt: skip
    out += [prop("cve", f"  detected: {c}", p, CVE_TARGET) for c, p in cwe["by_class"].items()]
    one = d["single_function_fixes"]
    roc1 = one["roc_auc"]
    out.append(row("cve", "rule risk ROC-AUC, single-function fixes", roc1["value"], CVE_TARGET,
                   lo=roc1["lo"], hi=roc1["hi"], n=one["snapshots"],
                   note="less label noise"))  # fmt: skip
    out.append(prop("cve", "CVE function detected, single-function fixes",
                    one["cwe_detection"], CVE_TARGET, "less label noise"))  # fmt: skip
    return out


def fusion_rows(d: dict[str, Any]) -> list[Row]:
    out = []
    for labels in ("noisy", "clean"):
        s = d[labels]
        lo, hi = s["ci95"]["fusion"]["roc_auc"]
        out.append(row("cve", f"calibrated fusion ROC-AUC, CVE functions, {labels} labels",
                       s["scores"]["fusion"]["roc_auc"], CVE_TARGET, lo=lo, hi=hi,
                       n=s["positives"], note="held-out repos; not shipped"))  # fmt: skip
    return out


def semantic_clone_rows(d: dict[str, Any]) -> list[Row]:
    """BigCloneBench recall of the verifier, read from the table in SEMANTIC.md."""
    lines = [x.strip().strip("|").split("|") for x in d["text"].splitlines() if x.startswith("|")]
    table = {cells[0].strip(): [c.strip() for c in cells[1:]] for cells in lines}
    out = []
    for kind, cell in zip(table["Recall"], table["candidates + verify"], strict=True):
        value, *span = (float(x) for x in re.findall(r"\d+\.\d+", cell))
        lo, hi = span or (None, None)
        if lo is None and value >= CORE:
            continue  # T1/T2: no interval recorded, so neither passed nor missed
        out.append(row("core", f"semantic clone recall, BigCloneBench {kind}", value, CORE,
                       lo=lo, hi=hi, note="verifier not wired into the product"))  # fmt: skip
    return out


BUILDERS = {
    "corpus": corpus_rows, "callgraph": callgraph_rows, "callgraph_js": callgraph_js_rows, "blast": blast_rows, "test_selection": selection_rows,
    "dead_code": dead_rows, "orphans": orphan_rows, "clones": clone_rows, "embed": embed_rows, "llm_patch": llm_rows,
    "gnn": gnn_rows, "cve_rules": cve_rows,
    "fusion": fusion_rows, "semantic_clones": semantic_clone_rows,
}  # fmt: skip


def assemble(loaded: dict[str, Loaded | None]) -> list[Row]:
    """Every row of every benchmark; a missing one yields a single NOT MEASURED line."""
    rows: list[Row] = []
    for name, build in BUILDERS.items():
        got = loaded.get(name)
        if got is None:
            missing = row("-", name, None, None, note=f"no {SOURCES[name]} here")
            rows.append(missing)
            continue
        data, source, date = got
        rows += [{**r, "source": source, "date": date} for r in build(data)]
    return rows


def render(rows: list[Row]) -> str:
    """The Markdown table."""

    def num(x: float | None) -> str:
        return "-" if x is None else f"{x:.0f}" if x > 1 else f"{x:.3f}"

    lines = [
        "| Group | Metric | Value | 95% CI | n | Target | Status | Goal 0.93 | Source (date) | Note |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        span = "-" if r["lo"] is None else f"{r['lo']:.3f}-{r['hi']:.3f}"
        source = f"{r['source']} ({r['date']})" if r.get("source") else "-"
        lines.append(
            f"| {r['group']} | {r['metric']} | {num(r['value'])} | {span} | "
            f"{'-' if r['n'] is None else r['n']} | "
            f"{'-' if r['target'] is None else r['target']} | {r['status']} | {r['goal'] or '-'} | {source} | "
            f"{r['note']} |"
        )
    return "\n".join(lines) + "\n"


README_MARKS = ("<!-- accuracy:start (scripts/eval_all.py) -->", "<!-- accuracy:end -->")
_RESULTS = {"PASS": "PASS", "FAIL": "not reached", "UNREVIEWED (not independent)": "unreviewed"}
_COUNTED = ("PASS", "not reached", "not proven", "unreviewed", "unmeasured")


def _result(r: Row) -> str:
    """README verdict; an under-sampled value at or above target is unproven, not missed."""
    if r["status"] == "INSUFFICIENT":
        return "not proven" if r["value"] >= r["target"] else "not reached"
    return _RESULTS.get(r["status"], "unmeasured")


def readme_table(rows: list[Row]) -> str:
    """Every targeted metric except per-class and per-band breakdowns and the removed GNN run."""
    body, results = [], []
    for r in rows:
        name = r["metric"]
        broken_down = name.startswith(" ") or ", near " in name or ", type " in name
        removed = "GNN was removed" in r["note"]
        unmeasured = r["value"] is None
        if broken_down or removed or (r["target"] is None and not unmeasured):
            continue
        result = _result(r)
        value = "-" if unmeasured else f"{r['value']:.3f}"
        span = "-" if r["lo"] is None else f"{r['lo']:.3f}-{r['hi']:.3f}"
        n = "-" if r["n"] is None else r["n"]
        results.append(result)
        body.append(
            f"| {name} | {value} | {span} | {n} | {r['target'] or '-'} | {result} | {r['note']} |"
        )
    counts = ", ".join(f"{results.count(k)} {k}" for k in _COUNTED if k in results)
    return (
        f"Of {len(results)} metrics: {counts}.\n\n"
        "| Metric | Value | 95% CI | n | Target | Result | Note |\n|---|---|---|---|---|---|---|\n"
        + "\n".join(body)
    )


def readme(text: str, rows: list[Row]) -> str:
    """README.md with the block between the accuracy markers regenerated."""
    start, end = README_MARKS
    head, _, rest = text.partition(start)
    _, found, tail = rest.partition(end)
    if not found:
        raise ValueError("README.md has no accuracy markers")
    return f"{head}{start}\n{readme_table(rows)}\n{end}{tail}"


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
    from eval_callgraph import EXTERNAL, TRACES, measure
    from eval_corpus import checkout

    specs = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text())["repos"]
    repos = {"axiom": ROOT} | {n: checkout(n, specs[n], CACHE) for n in EXTERNAL}
    out = {}
    for name, path in repos.items():
        trace = next(TRACES.glob(f"{name}.json*"), None)
        result, sites, errors = measure(path.resolve(), trace)
        out[name] = result | {"jedi_sites": sites, "jedi_errors": errors}
    write_result(ROOT / SOURCES["callgraph"], {"repos": out})


def summary(rows: list[Row], loaded: dict[str, Loaded | None], gaps: str) -> str:
    """eval/SUMMARY.md."""
    text = (
        "<!-- Generated by scripts/eval_all.py; edit eval/GAPS.md for the backlog. -->\n"
        "# AXIOM accuracy\n\nTargets: core and AI 0.90 (goal 0.93), weak areas (CVE) 0.85. "
        "PASS needs n >= 30 and a 95% interval wholly at or above the target; "
        "INSUFFICIENT means too few cases or a straddling interval. Proportions use Wilson "
        "intervals, widened by a repository-cluster bootstrap.\n\n" + render(rows)
    )
    if cve := loaded.get("cve_rules"):
        text += "\nCVE dataset filters:\n\n" + "".join(f"- {x}\n" for x in cve[0]["filters"])
    return text + (f"\n{gaps}" if gaps else "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--run", nargs="*", choices=("corpus", "callgraph"), default=[])
    mode.add_argument("--check", action="store_true", help="diff, write nothing")
    a = ap.parse_args(argv)
    for name in a.run or []:
        {"corpus": run_corpus, "callgraph": run_callgraph}[name]()
    loaded = {n: load(n) for n in SOURCES}
    rows = assemble(loaded)
    gaps = ROOT / "eval" / "GAPS.md"
    wanted = {
        ROOT
        / "eval"
        / "SUMMARY.md": summary(
            rows, loaded, gaps.read_text(encoding="utf-8") if gaps.exists() else ""
        ),
        ROOT / "eval" / "summary.json": json.dumps(rows, indent=1) + "\n",
        ROOT / "README.md": readme((ROOT / "README.md").read_text(encoding="utf-8"), rows),
    }
    if a.check:
        stale = False
        for path, text in wanted.items():
            old = path.read_text(encoding="utf-8") if path.exists() else ""
            diff = difflib.unified_diff(
                old.splitlines(), text.splitlines(), str(path), "regenerated", lineterm=""
            )
            for line in diff:
                stale = True
                print(line)
        return int(stale)
    for path, text in wanted.items():
        path.write_text(text, encoding="utf-8")
    print(render(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
