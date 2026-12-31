# The benchmark scripts' table assembly and labelling rules, on tiny hand-made inputs.
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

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


def test_table_assembly_marks_status_missing_and_pending(tmp_path: Path) -> None:
    p = {"value": 0.5, "lo": 0.3, "hi": 0.7, "k": 50, "n": 100}
    high = {"value": 0.99, "lo": 0.97, "hi": 1.0, "k": 990, "n": 1000}
    llm = {"model": "m", "findings": 12, "not_asked": {"module level": 6}, "verified": p,
           "gated": high, "within_product_timeout": p}  # fmt: skip
    rows = eval_all.assemble({"llm_patch": (llm, "f", "d")})
    status = {r["metric"]: r["status"] for r in rows}
    assert status["LLM patch verified acceptance"] == "FAIL"
    assert status["LLM patch gated (compiles, finding gone, nothing new)"] == "PASS"
    assert status["corpus"] == status["cve_rules"] == "NOT MEASURED"
    assert status["embed"] == status["similar_edges"] == "PENDING MERGE"
    assert status["gnn"] == "NOT MEASURED"  # merged: a missing file is not "pending"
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
