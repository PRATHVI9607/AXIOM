# Tests for the clean CVE labels and the calibrated fusion trainer (no network).
"""Refactor/move exclusion, pre/post pairs, logistic fit, isotonic, grouping and ship rule."""

from __future__ import annotations

import importlib.util
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = sys.modules[name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build = _load("build_cve_dataset")
labels = _load("cve_labels")
fusion = _load("train_fusion")

PRE = """def run(x):
    return eval(x)


def rename(value):
    total = value + 1
    return total


def comment(y):
    return y  # old


def grow(z):
    return z


def moved(q):
    return q * 2
"""
POST = """def moved(q):
    return q * 2


def run(x):
    return int(x)


def rename(amount):
    total = amount + 1
    return total


def comment(y):
    return y  # new


def grow(z):
    check(z)
    return z
"""


def _files(text: str) -> dict[str, Any]:
    from axiom.services.ast_service import get_parser

    return {"a.py": get_parser().parse_file("a.py", text)}


def test_clean_labels_exclude_cosmetic_rename_move_and_insert_only_changes() -> None:
    hunks = {"a.py": [(2, 1), (5, 2), (11, 1), (14, 0), (18, 2)]}
    got = labels.clean_labels(_files(PRE), _files(POST), hunks)
    name = {f.id: f.function_name for f in _files(PRE)["a.py"]}
    assert {name[i] for i in got.touched} == {"run", "rename", "comment", "grow", "moved"}
    assert {name[i]: f.function_name for i, f in got.changed.items()} == {"run": "run"}
    assert not got.single  # other functions were touched too
    assert labels.clean_labels(_files(PRE), _files(POST), {"a.py": [(2, 1)]}).single


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("f ( x ) : return eval ( x )", "f ( x ) : return int ( x )"),
        ("if a and b : a b", "if a or b : a b"),
        ("x = yaml . load ; x", "x = yaml . safe ; x"),
        ("v = FullLoader", "v = SafeLoader"),
        ("a = 1 ; b = a", "b = 1 ; b = b"),
    ],
)
def test_a_security_relevant_edit_is_not_a_rename(old: str, new: str) -> None:
    assert not labels.is_rename(tuple(old.split()), tuple(new.split()))
    assert labels.is_rename(("v", "=", "1", ";", "v"), ("w", "=", "1", ";", "w"))


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_snapshot_has_both_label_sets_and_a_scored_pair(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        cmd = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    (tmp_path / "a.py").write_text(
        "def safe():\n    return 1\n\n\ndef run(x):\n    return eval(x)\n"
    )
    git("add", "."), git("commit", "-qm", "v")
    (tmp_path / "a.py").write_text(
        "def safe():\n    return 1\n\n\ndef run(x):\n    return int(x)\n"
    )
    git("commit", "-qam", "fix")
    got = fusion.snapshot(tmp_path / ".git", git("rev-parse", "HEAD"), {})
    assert got is not None and got.single and got.pre == [1]
    assert got.noisy.tolist() == got.clean.tolist() == [0, 1]
    assert got.rows[1]["signal:eval_call"] == 1.0 and "signal:eval_call" not in got.post[0]
    assert got.rows[1]["rule"] > got.post[0]["rule"]
    assert any(k.startswith("patch:") for k in got.rows[1])


def test_logistic_regression_recovers_the_informative_column() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(size=(20_000, 3)).astype(np.float32)
    y = rng.random(20_000) < 1 / (1 + np.exp(-(2 * x[:, 0] - 1)))
    model = fusion.fit_logistic(x, y, np.arange(20_000), np.arange(3), 1.0)
    raw = model.coef / model.scale
    assert raw == pytest.approx([2, 0, 0], abs=0.08)
    assert model.intercept == pytest.approx(-1, abs=0.08)
    assert fusion.auc(y, model.score(x)) > 0.85


def test_isotonic_pools_violators_and_stays_monotone() -> None:
    knots, p = fusion.isotonic(np.array([1.0, 2.0, 3.0, 4.0]), np.array([0, 1, 0, 1]))
    assert np.interp([1.0, 2.0, 3.0, 4.0], knots, p).tolist() == [0.0, 0.5, 0.5, 1.0]
    assert (np.diff(p) >= 0).all()


def test_repo_groups_join_forks_and_shared_advisories() -> None:
    keys = fusion.repo_groups(["a/x", "b/x", "c/y", "d/z"], [["A"], [], ["A"], ["B"]])
    assert keys[0] == keys[1] == keys[2] != keys[3]


def test_ship_needs_every_interval_above_zero() -> None:
    def report(low: float) -> dict[str, Any]:
        ci = {f"fusion - {b}": {m: [low, 1] for m in fusion.METRICS} for b in ("rules", "logreg")}
        return {"noisy": {"ci95": ci}, "clean": {"ci95": ci}}

    assert fusion.ship(report(0.01))
    bad = report(0.01)
    bad["clean"] = report(-0.01)["clean"]
    assert not fusion.ship(bad)


def test_repos_the_rules_were_written_against_are_never_held_out() -> None:
    assert fusion.tuned_repos()
    empty = np.zeros(0)
    keys = [f"r{i}" for i in range(200)]
    tuned = np.ones(200, bool)
    tuned[::2] = False
    data = fusion.Data([], *[empty] * 5, keys, empty, empty, tuned, [[k] for k in keys])
    held = fusion.held_out(data)
    assert held.any() and not (held & tuned).any()
    split = fusion.run_repos(data)
    assert split["test"] == sorted(k for k, h in zip(keys, held, strict=True) if h)
    assert len(split["train"]) + len(split["test"]) == 200


@pytest.mark.parametrize("wins", [False, True])
def test_train_writes_a_loadable_model_only_when_it_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wins: bool
) -> None:
    import json

    rng = np.random.default_rng(0)
    (tmp_path / "features").mkdir()
    for r in range(60):
        rows, y = [], (rng.random(40) < 0.2).astype(np.int8)
        y[0] = 1
        for label in y:
            hot = bool(label) if rng.random() < 0.8 else bool(rng.random() < 0.2)
            rows.append({"rule": float(rng.random()), "size:loc": float(rng.random())})
            if hot:
                rows[-1]["signal:eval_call"] = 1.0
                rows[-1]["near:x"] = 1.0
        snap = fusion.Snapshot(rows, y, y.copy(), [0], [{"rule": 0.0}], True)
        fusion.save_repo(tmp_path / "features" / f"o__r{r}", f"o/r{r}", [([f"A{r}"], snap)])
    fusion.save_repo(tmp_path / "features" / "o__none", "o/none", [])
    monkeypatch.setattr(fusion, "ship", lambda report: wins)
    report = fusion.train(tmp_path, rounds=20)
    assert report["clean"]["scores"]["fusion"]["roc_auc"] > 0.7
    assert report["pairwise"]["pairs"] == report["groups"]["test"]
    assert (tmp_path / "model.json").exists() == wins
    if not wins:
        return
    model = json.loads((tmp_path / "model.json").read_text())
    assert len(model["coef"]) == len(model["features"]) == report["features"]


def test_collect_finishes_more_repos_than_a_worker_recycle_limit(tmp_path: Path) -> None:
    repos = [f"o/r{i}" for i in range(20)]
    (tmp_path / "features").mkdir()
    for repo in repos:  # already collected, so no network: each task returns at once
        fusion.save_repo(tmp_path / "features" / repo.replace("/", "__"), repo, [])
    code = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); from pathlib import Path\n"
        "import train_fusion as t\n"
        f"t.ds.select_repos = lambda *_: [(r, 'npm', []) for r in {repos!r}]\n"
        f"t.collect(Path({str(tmp_path)!r}), 1, 1, 1)\n"
    )
    # a subprocess in its own session: a deadlocked pool cannot be interrupted from inside
    with subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True
    ) as proc:
        try:
            out, _ = proc.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            raise
    assert "20/20 repos" in out
