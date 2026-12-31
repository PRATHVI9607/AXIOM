"""Semantic clones in the shared blind sheet: stratified sample, merge and weighted precision."""

import hashlib
import json
from collections import Counter

import numpy as np
import pytest

from axiom.services import clone_verify as cv
from scripts import eval_semantic_clones as ev


def _pair(band, n):
    side = f"a.py:{n}"
    return {"id": f"{band}{n}", "repo": "r", "band": band, "a": side, "b": side}


def test_the_sample_is_shared_between_bands():
    pairs = [_pair("strong", n) for n in range(100)] + [_pair("verified", n) for n in range(5)]
    picked = ev.stratify(pairs, 20)
    assert Counter(p["band"] for p in picked) == {"strong": 15, "verified": 5}


def test_pairs_join_the_existing_sheet_without_touching_its_verdicts(tmp_path):
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "a.py").write_text("def f(x):\n    return x + 1\n")
    theirs = "# head\n\n## old1\nverdict: clone\n\n```python\n## a comment, not a section\n```\n"
    merged = ev.append_sections(theirs, [_pair("strong", 1)], tmp_path)
    assert merged.startswith("# head\n")
    assert ev.parse_sheet(merged) == {"old1": "clone", "strong1": None}
    assert "strong" not in merged.replace("strong1", "")  # the band is not shown
    assert ev.append_sections(merged, [_pair("strong", 1)], tmp_path).count("## strong1") == 1
    assert "```python\n## a comment, not a section\n```" in merged


def test_precision_is_weighted_and_skips_unsure_and_other_samples():
    key = {
        "pairs": {"1": "strong", "2": "verified", "3": "verified"},
        "population": {"strong": 30, "verified": 10},
    }
    lines = ev.precision_report({"1": "clone", "2": "not", "3": "unsure", "x": "not"}, key)
    assert any(line.startswith("new detector: precision 0.750") for line in lines)


def test_identical_code_under_two_ids_stays_on_one_side_of_the_split():
    """Regression: the split was by id, so a copy could be in dev and in test."""
    code = "int f(int a) {\n  // one\n  return a + 1;\n}"
    copy = "int f(int a) { return a + 1; /* two */ }"
    sides = ev.split({i: (code, copy)[i % 2] for i in range(40)})
    assert len(set(sides.values())) == 1


def test_thresholds_are_the_most_recall_within_the_false_positive_budget():
    lcs = np.array([0.9, 0.62, 0.55, 0.3])
    tree = np.array([0.9, 0.72, 0.9, 0.3])
    label = np.array([1, 3, 0, 0])
    assert ev.pick_thresholds(lcs, tree, label) == {"MIN_LCS": 0.6, "MIN_TREE": 0.7}


def test_the_detector_uses_the_recorded_tuning_output():
    assert json.loads(ev.THRESHOLDS.read_text()) == {
        "MIN_LCS": cv.MIN_LCS,
        "MIN_TREE": cv.MIN_TREE,
    }


def test_the_key_is_outside_the_repository_and_must_match_its_hash(tmp_path, monkeypatch):
    assert not ev.KEY.is_relative_to(ev.ROOT)
    key, digest = tmp_path / "key.json", tmp_path / "key.sha256"
    monkeypatch.setattr(ev, "KEY", key)
    monkeypatch.setattr(ev, "KEY_HASH", digest)
    key.write_text('{"pairs": {}}')
    digest.write_text(hashlib.sha256(key.read_bytes()).hexdigest() + "\n")
    assert ev.read_key() == {"pairs": {}}
    key.write_text('{"pairs": {"1": "strong"}}')
    with pytest.raises(SystemExit, match="does not match"):
        ev.read_key()
