# The benchmark scripts' table assembly and labelling rules, on tiny hand-made inputs.
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import eval_all  # noqa: E402
import eval_clones  # noqa: E402
import eval_cve_rules  # noqa: E402
import eval_dead_code as dead  # noqa: E402
from evalcommon import ci, proportion  # noqa: E402

MODULE = """
import atexit

__all__ = ["exported"]

def exported():
    return 1

def _never():
    return 2

def _recursive(n):
    return _recursive(n - 1)

def _ran():
    return 3

def _by_name():
    return 4

def visit_thing():
    return 5

@atexit.register
def _registered():
    return 6

def public():
    return getattr(object, "_by_name"), getattr(object, f"visit_{1}")

class _C:
    def hook(self):
        return 7
"""


def _labels(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "m.py").write_text(MODULE)
    defs, refs, table = dead.scan(tmp_path)
    by_name = {d.name: d for d in defs}
    executed = set(by_name["_ran"].body)
    hooks = {("m.py", by_name["hook"].line)}
    return {d.name: dead.label(d, refs, executed, hooks, table)[0] for d in defs}


def test_dead_code_labelling_rules(tmp_path: Path) -> None:
    assert _labels(tmp_path) == {
        "exported": "ambiguous",  # public, never run
        "_never": "dead",
        "_recursive": "dead",  # a call from its own body is not a use
        "_ran": "alive",
        "_by_name": "alive",  # getattr string
        "visit_thing": "ambiguous",  # f"visit_{...}"
        "_registered": "ambiguous",
        "public": "ambiguous",
        "hook": "alive",
    }


def test_dead_code_summary_bands() -> None:
    rows = [
        {"repo": "a", "label": "dead", "band": "high"},
        {"repo": "a", "label": "alive", "band": "low"},
        {"repo": "a", "label": "ambiguous", "band": "low"},
        {"repo": "a", "label": "dead", "band": None},
    ]
    s = dead.summarise(rows)
    assert s["high"]["precision"]["value"] == 1.0 and s["high"]["recall_up_to"]["value"] == 0.5
    assert s["low"]["precision"]["value"] == 0.0 and s["low"]["ambiguous"] == 1
    assert s["medium"]["precision"]["value"] is None
    assert s["all"]["recall"]["value"] == 0.5


def test_clone_oracle_ignores_names_literals_and_docstrings() -> None:
    a = 'def f(x):\n    """Doc."""\n    total = x + 1\n    return total * 2  # c\n'
    b = "    def g(y):\n        acc = y + 5\n        return acc * 7\n"
    c = "def h(y):\n    while y:\n        y = work(y, key=None)\n    return [y]\n"
    assert eval_clones.similarity(eval_clones.tokens(a), eval_clones.tokens(b))[0]
    assert not eval_clones.is_clone(eval_clones.tokens(a), eval_clones.tokens(c))


def test_cve_labels_and_split() -> None:
    spans = [(1, 10), (3, 5), (20, 25)]
    assert eval_cve_rules.touched(spans, [(4, 1)]) == {1}  # innermost
    assert eval_cve_rules.touched(spans, [(25, 0)]) == set()  # inserted after the function
    diff = "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -4,2 +4 @@\n--- a/not\n"
    assert eval_cve_rules.changed_lines(diff) == {"x.py": [(4, 2)]}
    share = sum(eval_cve_rules.in_test_split(f"o/repo{i}") for i in range(2000)) / 2000
    assert 0.11 < share < 0.19


def test_interval_never_claims_certainty() -> None:
    lo, hi = ci([(10, 10)])
    assert 0.6 < lo < 1.0 and hi == 1.0
    lo, hi = ci([(50, 100)])
    assert lo < 0.5 < hi
    assert proportion(0, 0)["value"] is None


def test_table_assembly_marks_status_and_missing(tmp_path: Path) -> None:
    p = {"value": 0.5, "lo": 0.3, "hi": 0.7, "k": 50, "n": 100}
    high = {"value": 0.99, "lo": 0.97, "hi": 1.0, "k": 990, "n": 1000}
    llm = {"model": "m", "findings": 12, "not_asked": {"module level": 6}, "verified": p,
           "gates": high, "first_gates": high, "first_verified": p, "within_product_timeout": p}  # fmt: skip
    rows = eval_all.assemble({"llm_patch": (llm, "f", "d")})
    status = {r["metric"]: r["status"] for r in rows}
    assert status["LLM patch verified (gates and benign-input property check)"] == "FAIL"
    assert status["LLM patch gates (compiles, finding gone, nothing new)"] == "PASS"
    assert status["corpus"] == status["cve_rules"] == "NOT MEASURED"
    assert status["embed"] == status["gnn"] == "NOT MEASURED"
    assert "| 0.500 | 0.300-0.700 | 100 | 0.9 | FAIL | not met | f (d) |" in eval_all.render(rows)
    assert eval_all.load("clones", tmp_path) is None


def test_pass_needs_enough_cases_and_an_interval_above_the_target() -> None:
    def status(value: float, n: int, lo: float, hi: float) -> str:
        return str(eval_all.row("g", "m", value, 0.95, lo=lo, hi=hi, n=n)["status"])

    assert eval_all.row("core", "m", 0.95, 0.90, lo=0.92, hi=0.97, n=500)["goal"] == "not met"
    assert eval_all.row("core", "m", 0.96, 0.90, lo=0.94, hi=0.97, n=500)["goal"] == "met"
    assert status(1.0, 1, 0.2, 1.0) == "INSUFFICIENT"  # 1/1 proves nothing
    assert status(0.96, 100, 0.90, 0.99) == "INSUFFICIENT"  # straddles the target
    assert status(0.99, 1000, 0.98, 1.0) == "PASS"
    assert status(0.50, 100, 0.40, 0.60) == "FAIL"
    assert eval_all.row("g", "m", 0.99, 0.95, n=1000)["status"] == "INSUFFICIENT"  # no interval


def test_wilson_and_repository_clusters() -> None:
    lo, hi = ci([(8, 9)])
    assert (round(lo, 3), round(hi, 3)) == (0.565, 0.980)
    pooled = ci([(100, 200)])
    split = ci([(100, 100), (0, 100)])  # the same counts, all the variation between repositories
    assert split[0] < pooled[0] and split[1] > pooled[1]


def test_dead_code_truth_skips_external_protocol_overrides() -> None:
    """Regression: DebugLogger.getEffectiveLevel and file-object methods were labelled dead."""
    module = """
import logging
from http.cookies import Morsel
import somewhere

class DebugLogger(logging.Logger): pass
class _Cookie(Morsel): pass
class _Proxy:
    def __getattr__(self, name): return name
class _Child(DebugLogger): pass
class _Unknown(somewhere.Base): pass
class _Plain: pass
"""
    table = dead.classes("m.py", ast.parse(module))
    assert dead.external_protocol("DebugLogger", "getEffectiveLevel", table)
    assert dead.external_protocol("_Child", "getEffectiveLevel", table)  # through a repo base
    assert dead.external_protocol("_Cookie", "OutputString", table)
    assert dead.external_protocol("_Proxy", "sendall", table)
    assert dead.external_protocol("_Unknown", "anything", table)
    assert dead.external_protocol("DebugLogger", "_mine", table) is None
    assert dead.external_protocol("_Plain", "_mine", table) is None


def test_clone_fragments_pair_by_offset_not_by_position() -> None:
    a = [("x.py", 10), ("x.py", 30)]
    b = [("y.py", 130)]  # only the second function of the fragment is covered on this side
    assert eval_clones.aligned(a, b, 10, 110) == [(("x.py", 30), ("y.py", 130))]


def test_cve_summary_is_json_serialisable() -> None:
    """Regression: numpy integers reached the result file and the run died after scoring."""
    sample = {
        "repo": "o/r", "commit": "a" * 40, "cwe": ["CWE-89"], "risk": [0.9, 0.1],
        "label": [1, 0], "vulnerable": [{"function": "f.py:g", "classes": ["sql_injection"]}],
    }  # fmt: skip
    out = json.loads(json.dumps(eval_cve_rules.summarise([sample, sample | {"repo": "o/s"}], 20)))
    assert out["gate_precision"]["k"] == 2 and out["single_function_fixes"]["snapshots"] == 2
    roc = out["single_function_fixes"]["roc_auc"]
    assert roc["lo"] <= roc["value"] <= roc["hi"]


def test_upper_bound_below_target_fails_whatever_the_count() -> None:
    """Regression: ssrf 0/13 was INSUFFICIENT although even its upper bound misses the target."""
    p = proportion(0, 13)
    got = eval_all.row("cve", "ssrf", p["value"], 0.85, lo=p["lo"], hi=p["hi"], n=13)
    assert got["status"] == "FAIL"


def _clone_repo() -> dict:
    def pair(i: int, **extra: object) -> dict:
        return {"repo": "r", "a": f"m.py:{i}", "b": f"n.py:{i}", **extra}

    return {
        "r": {
            "reported": [pair(1), pair(2)],
            "candidates": [pair(1, found=True), pair(3, found=False)],
        }
    }


def test_drawn_labels_are_blind_and_keep_both_tags() -> None:
    """Regression: the drawn file said which sample a pair came from, and a pair in both
    samples lost its candidate tag."""
    rows, key = eval_clones.draw_labels(_clone_repo())
    assert all(set(r) == {"id", "repo", "a", "b", "verdict"} for r in rows)
    both = next(r["id"] for r in rows if r["a"] == "m.py:1")
    assert key[both] == ["candidate", "reported"]
    for r in rows:
        r["verdict"] = "clone"
    labels = {"labelled_by": "x", "blind_human": False, "pairs": rows}
    got = eval_clones.judged(_clone_repo(), labels, key)
    assert (got["precision"]["k"], got["precision"]["n"]) == (2, 2)
    assert (got["recall"]["k"], got["recall"]["n"]) == (1, 2)


def test_sheet_shows_whole_functions_and_reads_verdicts_back(tmp_path: Path) -> None:
    body = "def f(x):\n" + "".join(f"    x += {i}\n" for i in range(30)) + "    return x\n"
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "m.py").write_text(body)
    pairs = [{"id": "abc123", "repo": "r", "a": "m.py:1", "b": "m.py:1", "verdict": None}]
    sheet = eval_clones.render_sheet(pairs, tmp_path)
    assert "x += 29" in sheet and "reported" not in sheet and "candidate" not in sheet
    assert eval_clones.parse_sheet(sheet) == {"abc123": None}
    assert eval_clones.parse_sheet(sheet.replace("verdict:", "verdict: unsure")) == {
        "abc123": "unsure"
    }


def test_unreviewed_hand_labels_are_not_a_result() -> None:
    p = {"value": 1.0, "lo": 0.99, "hi": 1.0, "k": 500, "n": 500}
    labelled = {"labelled_by": "an AI", "blind_human": False, "precision": p, "recall": p}
    data = {"precision": p, "strata": {}, "recall": p, "recall_type12": p, "recall_type3": p,
            "recall_jscpd": p, "labelled": labelled}  # fmt: skip
    rows = [r for r in eval_all.clone_rows(data) if "hand" in r["metric"]]
    assert [r["status"] for r in rows] == ["UNREVIEWED (not independent)"] * 2
    assert all(r["goal"] is None for r in rows)


def test_declared_removals_and_product_paths() -> None:
    assert not dead.declares_removal("removed unused imports")
    assert dead.declares_removal("Remove unused imports and dead code")
    assert dead.declares_removal("Remove the unused private stream helpers")
    assert not dead.is_product("bench/run.py") and not dead.is_product("benchmarks/x/y.py")
    assert dead.is_product("src/pkg/benchmark.py")


def test_check_fails_on_a_stale_summary_and_writes_nothing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(eval_all, "ROOT", tmp_path)
    (tmp_path / "eval").mkdir()
    (tmp_path / "README.md").write_text("a\n" + "\n".join(eval_all.README_MARKS) + "\nb\n")
    assert eval_all.main([]) == 0 and eval_all.main(["--check"]) == 0
    summary = tmp_path / "eval" / "SUMMARY.md"
    summary.write_text("old\n")
    assert eval_all.main(["--check"]) == 1
    assert summary.read_text() == "old\n"


def test_tracked_summary_matches_the_results() -> None:
    """eval/SUMMARY.md and summary.json are regenerated whenever a results file changes."""
    assert eval_all.main(["--check"]) == 0, "run: python scripts/eval_all.py"


def test_readme_table_says_what_passed_missed_and_was_not_measured() -> None:
    rows = [
        eval_all.row("core", "good", 0.99, 0.9, lo=0.97, hi=1.0, n=1000),
        eval_all.row("core", "unproven", 0.95, 0.9, lo=0.5, hi=1.0, n=5),
        eval_all.row("core", "short", 0.5, 0.9, lo=0.2, hi=0.95, n=5),
        eval_all.row("core", "absent", None, 0.9),
        eval_all.row("core", "self-labelled", 0.93, 0.9, lo=0.8, hi=1.0, n=40)
        | {"status": "UNREVIEWED (not independent)", "goal": None},
        eval_all.row("cve", "  detected: x", 0.1, 0.85),
        eval_all.row("ai", "info only", 0.5, None),
    ]
    start, end = eval_all.README_MARKS
    text = eval_all.readme(f"a\n{start}\nstale\n{end}\nb\n", rows)
    assert "Of 5 metrics: 1 PASS, 1 not reached, 1 not proven, 1 unreviewed, 1 unmeasured." in text
    assert "| unproven | 0.950 | 0.500-1.000 | 5 | 0.9 | not proven |" in text
    assert "| short | 0.500 | 0.200-0.950 | 5 | 0.9 | not reached |" in text
    assert "| self-labelled | 0.930 | 0.800-1.000 | 40 | 0.9 | unreviewed |" in text
    assert "| good | 0.990 | 0.970-1.000 | 1000 | 0.9 | PASS |  |" in text
    assert "stale" not in text and "detected" not in text and "info only" not in text
    assert text.startswith("a\n") and text.endswith("\nb\n")
    with pytest.raises(ValueError):
        eval_all.readme("no markers", rows)


def test_semantic_clone_rows_come_from_the_report() -> None:
    got = eval_all.load("semantic_clones")
    assert got
    rows = {r["metric"].split()[-1]: r for r in eval_all.semantic_clone_rows(got[0])}
    assert set(rows) == {"ST3", "MT3", "T4"}
    assert rows["MT3"]["status"] == rows["T4"]["status"] == "FAIL"


def test_load_refuses_a_shallow_clone(tmp_path: Path) -> None:
    """A shallow clone dates every file by the checkout commit, so undated results would lie."""
    src = tmp_path / "src"
    (src / "eval" / "embed").mkdir(parents=True)
    (src / eval_all.SOURCES["embed"]).write_text("{}")
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": "2020-01-02T00:00",
        "GIT_COMMITTER_DATE": "2020-01-02T00:00",
    }
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "results"], check=True, env=env)
    subprocess.run([*git, "commit", "-qm", "later", "--allow-empty"], check=True)
    shallow = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", f"file://{src}", str(shallow)], check=True
    )
    assert eval_all.load("embed", src)[2] == "2020-01-02"  # type: ignore[index]
    with pytest.raises(RuntimeError, match="fetch-depth"):
        eval_all.load("embed", shallow)


def test_a_refreshed_call_graph_result_feeds_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh wrote the names of the fields where their values belong."""
    eval_callgraph = pytest.importorskip("eval_callgraph")
    import eval_corpus

    row = {"edges": 50, "judged": 40, "tp": 40, "truth": 50, "precision": 1.0, "recall": 0.8}
    rows = {kind: dict(row) for kind in eval_callgraph.ROWS}
    saved: dict[str, dict] = {}
    monkeypatch.setattr(eval_callgraph, "measure", lambda root, trace: (rows, 9, 0))
    monkeypatch.setattr(eval_corpus, "checkout", lambda name, spec, cache: cache)
    monkeypatch.setattr(eval_all, "write_result", lambda path, payload: saved.update(payload))
    eval_all.run_callgraph()
    table = {r["metric"]: r["value"] for r in eval_all.callgraph_rows(saved)}
    assert table["call graph default CALLS precision"] == 1.0
    assert table["call graph default CALLS recall"] == pytest.approx(0.8)


def test_the_blast_row_is_the_pooled_held_out_result() -> None:
    one = {"recall": [0.4, 0.3, 0.5], "precision": [0.6, 0.5, 0.7]}
    pooled = {"broken_callers": 100, "axiom": one, "name_match": one}
    found = eval_all.blast_rows({"repos": {"aa": {}, "bb": {}}, "pooled": pooled})
    assert all(r["note"].startswith("aa, bb with") for r in found)
    static = {"recall": [0.3, 0.2, 0.4], "precision": [0.5, 0.4, 0.6]}
    with_calls = eval_all.blast_rows(
        {"repos": {"aa": {}}, "pooled": pooled | {"axiom_static": static}}
    )
    assert "recorded calls" in with_calls[0]["metric"] and "0.300" in with_calls[0]["note"]
    assert [(r["value"], r["target"], r["n"]) for r in found] == [
        (0.4, 0.85, 100),
        (0.6, 0.85, 100),
    ]
