# The benchmark scripts' table assembly and labelling rules, on tiny hand-made inputs.
from __future__ import annotations

import ast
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
    defs, refs = dead.scan(tmp_path)
    by_name = {d.name: d for d in defs}
    executed = set(by_name["_ran"].body)
    hooks = {("m.py", by_name["hook"].line)}
    return {d.name: dead.label(d, refs, executed, hooks)[0] for d in defs}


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
        {"label": "dead", "band": "high"},
        {"label": "alive", "band": "low"},
        {"label": "ambiguous", "band": "low"},
        {"label": "dead", "band": None},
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
    lo, hi = ci(10, 10)
    assert 0.6 < lo < 1.0 and hi == 1.0
    lo, hi = ci(50, 100)
    assert lo < 0.5 < hi
    assert proportion(0, 0)["value"] is None
    assert ast.literal_eval(str(eval_all.mean_ci([1.0, 1.0, 1.0])))[0] < 1.0


def test_table_assembly_marks_pass_fail_and_missing(tmp_path: Path) -> None:
    p = {"value": 0.5, "lo": 0.3, "hi": 0.7, "k": 5, "n": 10}
    loaded = {
        "llm_patch": (
            {
                "model": "m",
                "findings": 12,
                "verified": p,
                "gated": p | {"value": 0.96},
                "within_product_timeout": p,
            },
            "f",
            "d",
        )
    }
    rows = eval_all.assemble(loaded)
    status = {r["metric"]: r["status"] for r in rows}
    assert status["LLM patch verified acceptance"] == "FAIL"
    assert status["LLM patch gated (compiles, finding gone, nothing new)"] == "PASS"
    assert status["corpus"] == status["cve_rules"] == "NOT MEASURED"
    table = eval_all.render(rows)
    assert "| 0.500 | 0.300-0.700 | 10 | 0.95 | FAIL | f (d) |" in table
    assert eval_all.load("clones", None, tmp_path) is None
