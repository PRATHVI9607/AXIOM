"""Tests for the `axiom` CLI: check gate, git scoping, SARIF/github output, migrate, serve."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from axiom import cli

VULN = """\
import os


def run(cmd):
    os.system("ls " + cmd)
    eval(cmd)
    return cmd
"""

SAFE = """\
def add(a, b):
    return a + b
"""


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repo with a safe file on `main` and a vulnerable file added on a branch."""
    (tmp_path / "safe.py").write_text(SAFE)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "init")
    _git(tmp_path, "checkout", "-q", "-b", "feature")
    (tmp_path / "vuln.py").write_text(VULN)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "add vuln")
    return tmp_path


def test_check_gates_on_risky_function(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["check", str(repo), "--threshold", "0.3", "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 1 and report["failed"] is True
    assert any(f["file"] == "vuln.py" for f in report["findings"])
    assert report["max_risk"] >= 0.3


def test_check_passes_when_threshold_high(repo: Path) -> None:
    assert cli.main(["check", str(repo), "--threshold", "1.01"]) == 0


def test_base_scopes_to_changed_files(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["check", str(repo), "--base", "main", "--threshold", "0.3", "--format", "json"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert report["functions_in_scope"] < report["functions"]
    assert {f["file"] for f in report["findings"]} == {"vuln.py"}


def test_base_with_only_safe_change_passes(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "other")
    (repo / "safe.py").write_text(SAFE + "\n\ndef sub(a, b):\n    return a - b\n")
    _git(repo, "commit", "-q", "-am", "safe change")
    assert cli.main(["check", str(repo), "--base", "main", "--threshold", "0.7"]) == 0


def test_bad_base_is_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check", str(repo), "--base", "nope-ref"]) == 2
    assert "fetch" in capsys.readouterr().err


def test_sarif_output(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cli.main(["check", str(repo), "--threshold", "0.3", "--format", "sarif"])
    doc = json.loads(capsys.readouterr().out)
    assert doc["version"] == "2.1.0"
    run = doc["runs"][0]
    assert run["tool"]["driver"]["name"] == "AXIOM"
    res = run["results"][0]
    loc = res["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "vuln.py"
    assert loc["region"]["startLine"] >= 1


def test_github_annotations_and_files(repo: Path, tmp_path: Path, capsys) -> None:
    out_sarif, out_json = tmp_path / "o.sarif", tmp_path / "o.json"
    cli.main(
        [
            "check", str(repo), "--threshold", "0.3", "--format", "github",
            "--sarif", str(out_sarif), "--json", str(out_json),
        ]
    )  # fmt: skip
    assert "::warning file=vuln.py,line=" in capsys.readouterr().out
    assert json.loads(out_sarif.read_text())["version"] == "2.1.0"
    assert "max_risk" in json.loads(out_json.read_text())


def test_analyze_never_fails(repo: Path) -> None:
    assert cli.main(["analyze", str(repo), "--threshold", "0.0"]) == 0


def test_missing_path_is_error(tmp_path: Path) -> None:
    assert cli.main(["check", str(tmp_path / "nope")]) == 2


def test_serve_exits_2_on_startup_validation_error(monkeypatch, capsys) -> None:
    import axiom.core.security as sec

    def boom(_settings, _host) -> None:
        raise RuntimeError("refusing to bind 0.0.0.0 without auth")

    monkeypatch.setattr(sec, "validate_startup", boom)
    assert cli.main(["serve", "--host", "0.0.0.0"]) == 2
    assert "refusing" in capsys.readouterr().err


def test_migrate_creates_schema_via_alembic(tmp_path: Path) -> None:
    """Runs in a subprocess so the settings cache and engine of this process are untouched."""
    db = tmp_path / "m.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db}"}
    proc = subprocess.run(
        [sys.executable, "-m", "axiom.cli", "migrate"],
        env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    import sqlite3

    tables = {r[0] for r in sqlite3.connect(db).execute("select name from sqlite_master")}
    assert {"projects", "graph_snapshots", "alembic_version"} <= tables


def test_migrate_fails_loudly_on_bad_url() -> None:
    env = {**os.environ, "DATABASE_URL": "postgresql+asyncpg://x:y@127.0.0.1:1/z"}
    proc = subprocess.run(
        [sys.executable, "-m", "axiom.cli", "migrate"],
        env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert proc.returncode == 2 and "migration failed" in proc.stderr.lower()


def test_hostile_base_is_rejected_without_side_effects(repo: Path, tmp_path: Path) -> None:
    target = tmp_path / "pwned"
    rc = cli.main(["check", str(repo), f"--base=--output={target}"])
    assert rc == 2 and not target.exists()


def test_github_escaping() -> None:
    assert cli._gh_prop("a::b,c\nd%") == "a%3A%3Ab%2Cc%0Ad%25"
    assert cli._gh_escape("x:y,z\r\n") == "x:y,z%0D%0A"


def test_github_annotation_escapes_hostile_filename(tmp_path: Path, capsys) -> None:
    (tmp_path / "we::ird,name.py").write_text(VULN)
    cli.main(["check", str(tmp_path), "--threshold", "0.3", "--format", "github"])
    line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("::warning"))
    assert "file=we%3A%3Aird%2Cname.py," in line
