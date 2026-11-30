"""Unit tests: each supported pattern is detected, and patched where promised (PRD §7.6)."""

import pytest

from axiom.services.patch_service import PATTERNS, get_patch_generator

gen = get_patch_generator()

SAMPLES = {
    "sql_injection": "import sqlite3\ncur = sqlite3.connect('d').cursor()\n"
    'cur.execute(f"SELECT * FROM users WHERE id={uid}")',
    "command_injection": 'subprocess.run(f"ls {cmd}", shell=True)',
    "deserialization": "data = pickle.loads(blob)",
    "path_traversal": "open(request.args['file'])",
    "hardcoded_credentials": 'password = "hunter2"',
    "unchecked_null": "name = users.get(uid).name",
    "race_condition": "import threading\nself.counter += 1",
    "unsafe_eval": "result = eval(user_text)",
    "weak_hash": "h = hashlib.md5(data)",
}


def test_all_patterns_exist():
    assert {p.name for p in PATTERNS} == set(SAMPLES)
    assert len(PATTERNS) >= 7


@pytest.mark.parametrize("pattern,code", list(SAMPLES.items()))
def test_pattern_detected(pattern, code):
    assert pattern in gen.detect_patterns(code)
    assert any(c.pattern == pattern and c.line >= 1 for c in gen.generate(code))


@pytest.mark.parametrize(
    "pattern",
    [
        "sql_injection",
        "command_injection",
        "path_traversal",
        "hardcoded_credentials",
        "unsafe_eval",
        "weak_hash",
    ],
)
def test_promised_patches_are_verified(pattern):
    c = next(c for c in gen.generate(SAMPLES[pattern]) if c.pattern == pattern)
    assert c.verified and c.diff and c.patched and c.patched != c.original
    assert c.test_results == {"compiles": 1, "pattern_removed": 1, "scope_preserved": 1}
    assert 0.5 < c.confidence <= 1.0


@pytest.mark.parametrize("pattern", ["deserialization", "unchecked_null", "race_condition"])
def test_unpatchable_findings_are_honest(pattern):
    c = next(c for c in gen.generate(SAMPLES[pattern]) if c.pattern == pattern)
    assert not c.verified and c.diff == "" and c.patched == "" and c.description


def test_yaml_load_patched():
    c = gen.generate("import yaml\nx = yaml.load(s)\n")[0]
    assert c.verified and "yaml.safe_load(s)" in c.patched_file


def test_yaml_with_explicit_unsafe_loader_not_autopatched():
    c = gen.generate("import yaml\nx = yaml.load(s, Loader=yaml.Loader)\n")[0]
    assert not c.verified and c.diff == ""


def test_diff_uses_file_path_headers():
    c = gen.generate("import yaml\nx = yaml.load(s)\n", file_path="app/cfg.py")[0]
    assert c.file_path == "app/cfg.py"
    assert "--- a/app/cfg.py" in c.diff and "+++ b/app/cfg.py" in c.diff


def test_non_python_detection_only():
    js = "db.query(`SELECT * FROM t WHERE id=${id}`);\nconst apiKey = 'abcdef123456';\n"
    cands = gen.generate(js, language="javascript")
    assert {c.pattern for c in cands} == {"sql_injection", "hardcoded_credentials"}
    assert all(not c.verified and c.diff == "" and c.patched == "" for c in cands)


def test_unparseable_python_falls_back_without_patch():
    cands = gen.generate("def f(:\n    os.system(x)\n")
    assert cands and all(not c.verified and c.patched == "" for c in cands)


@pytest.mark.parametrize(
    ("src", "flagged"),
    [
        ("class C:\n    def m(self):\n        self.n += 1\n", False),
        ("import threading\nclass C:\n    def m(self):\n        self.n += 1\n", True),
        ("class C:\n    async def m(self):\n        self.n += 1\n", True),
    ],
)
def test_race_condition_needs_concurrency(src, flagged):
    assert any(c.pattern == "race_condition" for c in gen.generate(src)) is flagged
