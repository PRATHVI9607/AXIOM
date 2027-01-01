"""CLI insights/deadcode/impact commands and the report-only notes of `check --base`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from axiom import cli

FILES = {
    "a.py": "from b import helper\n\n\ndef run(x):\n    return helper(x) + 1\n",
    "b.py": "import a\nimport os\n\n\ndef helper(x):\n    if x > 100:\n        return a.run(x - 1)\n"
    "    return x * 2\n\n\ndef _old_parse(text):\n    parts = text.split(',')\n"
    "    return [p.strip() for p in parts if p]\n",
    "c.py": "".join(
        f"def {n}({a}):\n    total = 0\n    for item in {a}:\n        if item.price > 0:\n"
        "            total += item.price * item.qty\n    return total\n\n\n"
        for n, a in (("total_a", "items"), ("total_b", "things"))
    ),
    "tests/test_a.py": "from a import run\n\n\ndef test_run():\n    assert run(1) == 3\n",
    "examples/demo.py": "def _stale():\n    return 1\n",
}


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """`main` has the project; branch `feature` edits b.py (cycle, dead helper) and c.py (dups)."""
    for name, text in FILES.items():
        f = tmp_path / name
        f.parent.mkdir(exist_ok=True)
        f.write_text(text)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    (tmp_path / "b.py").write_text(FILES["b.py"] + "\n# touched\n")
    (tmp_path / "c.py").write_text(FILES["c.py"] + "\n# touched\n")
    _git(tmp_path, "commit", "-qam", "edit")
    return tmp_path


def _run(capsys, *argv: str) -> tuple[int, str]:
    code = cli.main(list(argv))
    return code, capsys.readouterr().out


def test_insights_text_explains_each_section(repo, capsys):
    code, out = _run(capsys, "insights", str(repo))
    assert code == 0
    assert "== Dead code ==" in out and "== Call cycles ==" in out
    assert (
        "dead candidate (high): _old_parse in b.py:11 — nothing mentions it anywhere; check, then delete."
        in out
    )
    assert "cycle: a.py → b.py → a.py. Cut b.py → a.py:" in out
    assert "unused import: os in b.py:2" in out
    assert "_stale" not in out  # examples are excluded unless --include-tests


def test_insights_json_only_and_paths_relative(repo, capsys):
    code, out = _run(capsys, "insights", str(repo), "--format", "json", "--only", "cycles,dead")
    data = json.loads(out)
    assert code == 0 and set(data) == {"dead", "dead_files", "cycles"}
    assert data["cycles"][0]["nodes"] == ["a.py", "b.py"]
    assert str(repo) not in out


def test_insights_sarif_levels_are_note(repo, capsys):
    _, out = _run(capsys, "insights", str(repo), "--format", "sarif")
    results = json.loads(out)["runs"][0]["results"]
    assert results and {r["level"] for r in results} == {"note"}


def test_insights_include_tests(repo, capsys):
    _, out = _run(capsys, "insights", str(repo), "--format", "json", "--only", "dead")
    names = {d["name"] for d in json.loads(out)["dead"]}
    _, out2 = _run(
        capsys, "insights", str(repo), "--format", "json", "--only", "dead", "--include-tests"
    )
    assert "_stale" not in names
    assert "_stale" in {d["name"] for d in json.loads(out2)["dead"]}


def test_insights_bad_args_exit_2(repo, capsys, tmp_path):
    assert cli.main(["insights", str(repo), "--only", "bogus"]) == 2
    assert cli.main(["insights", str(tmp_path / "nope")]) == 2
    assert "error:" in capsys.readouterr().err


def test_deadcode_min_confidence(repo, capsys):
    _, out = _run(capsys, "deadcode", str(repo), "--format", "json", "--min-confidence", "high")
    names = [d["name"] for d in json.loads(out)["dead"]]
    assert "_old_parse" in names and "helper" not in names
    code, text = _run(capsys, "deadcode", str(repo))
    assert code == 0 and "_old_parse" in text and "total_a" in text


def test_impact_formats_and_fail_safe(repo, capsys):
    for name, old, new in (("b.py", "x * 2", "x * 3"), ("c.py", "total = 0", "total = 1")):
        (repo / name).write_text((repo / name).read_text().replace(old, new))
    _git(repo, "commit", "-qam", "real edits")  # the fixture only touches comments
    # b.py changed: helper is reached by run <- test_run
    code, out = _run(capsys, "impact", str(repo), "--base", "main", "--format", "pytest")
    assert code == 0 and "tests/test_a.py::test_run" in out.split()
    _, lst = _run(capsys, "impact", str(repo), "--base", "main", "--format", "list")
    assert lst.splitlines() == ["tests/test_a.py::test_run"]
    data = json.loads(_run(capsys, "impact", str(repo), "--base", "main", "--format", "json")[1])
    assert data["run_all"] is True and data["tests"][0]["file_path"] == "tests/test_a.py"
    # c.py functions have no tests and no covered siblings -> run_all; --fail-safe prints ALL
    code, out = _run(
        capsys, "impact", str(repo), "--base", "main", "--format", "pytest", "--fail-safe"
    )
    assert code == 0 and out.strip() == "ALL"
    _, text = _run(capsys, "impact", str(repo), "--base", "main")
    assert "no test:" in text and "run the full suite" in text


def test_impact_bad_base_exit_2(repo, capsys):
    assert cli.main(["impact", str(repo), "--base", "nope"]) == 2
    assert "error:" in capsys.readouterr().err


def test_check_base_notes_are_report_only(repo, capsys):
    code, out = _run(capsys, "check", str(repo), "--base", "main", "--format", "github")
    assert code == 0  # notes never change the exit code
    assert "::notice file=b.py" in out and "title=AXIOM-DEAD-CODE" in out
    assert "::notice file=c.py" in out
    code, text = _run(capsys, "check", str(repo), "--base", "main")
    assert code == 0 and "report only" in text
    _, sarif = _run(capsys, "check", str(repo), "--base", "main", "--format", "sarif")
    levels = {r["ruleId"]: r["level"] for r in json.loads(sarif)["runs"][0]["results"]}
    assert levels and set(levels.values()) == {"note"}
    report = json.loads(_run(capsys, "check", str(repo), "--base", "main", "--format", "json")[1])
    assert report["failed"] is False and report["notes"]


def test_check_without_base_has_no_notes(repo, capsys):
    report = json.loads(_run(capsys, "check", str(repo), "--format", "json")[1])
    assert report["notes"] == []


def test_check_notes_do_not_mask_gate(repo, capsys):
    (repo / "bad.py").write_text(
        "import os\n\n\ndef run(cmd):\n    os.system('ls ' + cmd)\n    eval(cmd)\n    return cmd\n"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "vuln")
    assert cli.main(["check", str(repo), "--base", "main", "--threshold", "0.1"]) == 1


def test_notes_empty_scope_does_not_reparse(repo, capsys, monkeypatch):
    _git(repo, "checkout", "-q", "main")  # nothing changed vs main
    monkeypatch.setattr(cli, "load_project", lambda *a, **k: pytest.fail("re-parsed repo"))
    code, out = _run(capsys, "check", str(repo), "--base", "main", "--format", "json")
    assert code == 0 and json.loads(out)["notes"] == []


def test_notes_parse_tests_only_for_dead_candidates(repo, capsys, monkeypatch):
    calls = []
    real = cli.load_project
    monkeypatch.setattr(cli, "load_project", lambda *a, **k: calls.append(1) or real(*a, **k))
    _run(capsys, "check", str(repo), "--base", "main", "--format", "json")
    assert calls == [1]  # b.py has dead helper -> one full parse for liveness
    calls.clear()
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "f2")
    (repo / "d.py").write_text("X = 1\n")  # touched, but defines no function
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "d")
    _run(capsys, "check", str(repo), "--base", "main", "--format", "json")
    assert calls == []


def test_notes_failure_never_changes_exit_code(repo, capsys, monkeypatch):
    monkeypatch.setattr(cli, "compute_insights", lambda *a, **k: 1 / 0)
    code, out = _run(capsys, "check", str(repo), "--base", "main", "--format", "json")
    assert code == 0 and json.loads(out)["notes"] == []


def test_impact_uses_changed_line_ranges(repo, capsys, monkeypatch):
    # only `run` (line 4 of a.py, reached by test_run) changed: its siblings must not force ALL
    monkeypatch.setattr(cli, "_impact_changes", lambda root, base: {root / "a.py": [(4, 4)]})
    _, out = _run(
        capsys, "impact", str(repo), "--base", "main", "--format", "pytest", "--fail-safe"
    )
    assert out.strip() == "tests/test_a.py::test_run"


@pytest.mark.parametrize(
    "change",
    [("rm", "-q", "b.py"), ("mv", "b.py", "moved.py")],
    ids=["delete", "rename"],
)
def test_impact_removed_source_runs_all(repo, capsys, change):
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "removal")
    _git(repo, *change)
    _git(repo, "commit", "-qm", "remove")
    _, out = _run(
        capsys, "impact", str(repo), "--base", "main", "--format", "pytest", "--fail-safe"
    )
    assert out.strip() == "ALL"


def test_impact_config_above_the_project_runs_all(repo, capsys):
    """Analysing a subdirectory still sees lockfiles and config in the directories above it."""
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "lock")
    (repo / "poetry.lock").write_text("x\n")
    _git(repo, "add", "poetry.lock")
    _git(repo, "commit", "-qm", "lock")
    _, out = _run(capsys, "impact", str(repo / "tests"), "--base", "main", "--format", "json")
    data = json.loads(out)
    assert data["run_all"] is True and data["unmapped"] == ["../poetry.lock"]
