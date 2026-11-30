"""Matching and verdict logic of scripts/eval_corpus.py (offline)."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "eval_corpus", Path(__file__).resolve().parents[2] / "scripts" / "eval_corpus.py"
)
ev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev)


def finding(line=10, end=30, file="a.py", risk=0.8, signals=("sql_concat",), patches=()):
    return {
        "file": file, "line": line, "end_line": end, "risk": risk, "function": "f",
        "signals": list(signals), "patches": [{"pattern": p} for p in patches],
    }  # fmt: skip


def item(line=20, cls="sql_injection", file="a.py"):
    return {"file": file, "line": line, "class": cls}


def test_covers_window_file_and_class():
    f = finding()
    assert ev.covers(f, item(20)) and ev.covers(f, item(45)) and ev.covers(f, item(-4 + 10))
    assert not ev.covers(f, item(46)) and not ev.covers(f, item(20, "xss"))
    assert not ev.covers(f, item(20, file="b.py"))


def test_classes_from_signals_and_patches():
    f = finding(signals=("sql_format", "weak_hash"), patches=("hardcoded_credentials",))
    assert ev.classes_of(f) == {"sql_injection", "hardcoded_secret"}  # weak_hash unmapped


def test_score_repo_precision_recall():
    fs = [finding(), finding(line=200, end=210, signals=("xss",)), finding(risk=0.3, line=500)]
    r = ev.score_repo(fs, [item(20), item(100, "ssrf")], min_risk=0.5, gate=0.7)
    assert (r["findings"], r["matched"], r["recall"], r["precision"]) == (2, 1, 0.5, 0.5)
    assert [i["class"] for i in r["misses"]] == ["ssrf"]
    assert [f["line"] for f in r["false_positives"]] == [200]


def test_clean_repo_noise_and_verdict():
    r = ev.score_repo([finding(), finding(line=99, signals=("ssrf",), risk=0.6)], [], 0.5, 0.7)
    assert r["findings"] == 2 and r["gate_findings"] == 1 and r["precision"] == 0.0
    repos = {"c": {"clean": True}, "v": {}}
    v = ev.score_repo([finding()], [item(20), item(25), item(26)], 0.5, 0.7)
    assert ev.verdict(repos, {"c": r, "v": v}, 0.8, 0, 1) != []
    ok = ev.score_repo([], [], 0.5, 0.7)
    assert ev.verdict(repos, {"c": ok, "v": v}, 0.8, 0, 1) == []
