"""Tests for the `axiom` CLI: check gate, git scoping, SARIF/github output, migrate, serve."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from axiom import cli
from axiom.services.ast_service import get_parser
from axiom.services.patch_service import PatchGenerator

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


@pytest.mark.parametrize("tracked", [True, False])
def test_base_includes_uncommitted_edits(repo: Path, tracked: bool) -> None:
    """Risky code edited locally but not committed is in scope, tracked or new."""
    _git(repo, "checkout", "-q", "main")
    _git(repo, "checkout", "-q", "-b", "local")
    name = "safe.py" if tracked else "new.py"
    (repo / name).write_text(SAFE + "\n\n" + VULN if tracked else VULN)  # not committed
    assert cli.main(["check", str(repo), "--base", "main", "--threshold", "0.3"]) == 1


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
    from contextlib import closing

    with closing(sqlite3.connect(db)) as con:  # py3.13+ warns on unclosed connections
        tables = {r[0] for r in con.execute("select name from sqlite_master")}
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


@pytest.mark.parametrize(
    "rel",
    [
        "tests/a.py", "pkg/test/a.py", "web/__tests__/a.js", "x/fixtures/a.py", "testdata/a.go",
        "spec/a.rb", "test_a.py", "a_test.py", "a_test.go", "a.test.ts", "a.test.jsx",
        "a.spec.tsx", "FooTest.java", "FooTests.java", "pkg/conftest.py",
    ],
)  # fmt: skip
def test_is_test_path_matches(rel: str) -> None:
    assert cli.is_test_path(rel)


@pytest.mark.parametrize(
    "rel", ["src/app.py", "latest.py", "contest.py", "pkg/testing/a.py", "a.ts"]
)
def test_is_test_path_rejects_prod(rel: str) -> None:
    assert not cli.is_test_path(rel)


def test_tests_excluded_by_default_and_opt_in(tmp_path: Path, capsys) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(VULN)
    (tmp_path / "ok.py").write_text(SAFE)
    args = ["check", str(tmp_path), "--threshold", "0.3", "--format", "json"]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["findings"] == []
    assert cli.main([*args, "--include-tests"]) == 1


def test_test_file_credentials_are_fixtures_not_findings(tmp_path: Path, capsys) -> None:
    """Regression: a password literal in tests/ is a fixture; the same line in app code is flagged."""
    cred = 'def login():\n    password = "Zq8#vT2!pLm4xR9w"\n    return password\n'
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_login.py").write_text(cred)
    (tmp_path / "app.py").write_text(cred)
    args = ["check", str(tmp_path), "--format", "json", "--include-tests", "--no-cache"]
    cli.main(args)
    found = json.loads(capsys.readouterr().out)["findings"]
    by_file = {f["file"]: f for f in found}
    assert "hardcoded_secret" in by_file["app.py"]["signals"]
    assert any(p["pattern"] == "hardcoded_credentials" for p in by_file["app.py"]["patches"])
    assert "tests/test_login.py" not in by_file


def test_exclude_flag_and_axiomignore(tmp_path: Path) -> None:
    (tmp_path / "gen").mkdir()
    (tmp_path / "gen" / "v.py").write_text(VULN)
    args = ["check", str(tmp_path), "--threshold", "0.3"]
    assert cli.main(args) == 1
    assert cli.main([*args, "--exclude", "gen/*"]) == 0
    (tmp_path / ".axiomignore").write_text("# generated\ngen/*\n\n")
    assert cli.main(args) == 0


def test_base_report_mentions_excluded_tests(repo: Path, capsys) -> None:
    (repo / "test_new.py").write_text(VULN)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "tests")
    cli.main(["check", str(repo), "--base", "main", "--threshold", "1.01"])
    assert "excluded as tests" in capsys.readouterr().out


def test_module_level_secret_fails_gate_but_weak_hash_does_not(tmp_path: Path, capsys) -> None:
    (tmp_path / "cfg.py").write_text('API_KEY = "sk_live_abcdef1234567890abcdef"\n')
    assert cli.main(["check", str(tmp_path), "--threshold", "0.7", "--format", "json"]) == 1
    rep = json.loads(capsys.readouterr().out)
    row = next(f for f in rep["findings"] if f["function"] == "<module>")
    assert row["risk"] == 0.75 and row["signals"] == ["hardcoded_credentials"]
    assert row["blast_radius"] == 0 and row["line"] == 1

    other = tmp_path / "h"
    other.mkdir()
    (other / "h.py").write_text("import hashlib\nDIGEST = hashlib.md5(b'x').hexdigest()\n")
    assert cli.main(["check", str(other), "--threshold", "0.7"]) == 0


def test_pr_cannot_bypass_gate_via_axiomignore(repo: Path, capsys) -> None:
    (repo / ".axiomignore").write_text("*\n")
    (repo / "new.py").write_text(VULN)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "evade")
    assert cli.main(["check", str(repo), "--base", "main", "--threshold", "0.3"]) == 1


def test_axiomignore_from_base_is_honored(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    (repo / ".axiomignore").write_text("gen/*\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "ignore")
    _git(repo, "checkout", "-q", "-b", "pr")
    (repo / "gen").mkdir()
    (repo / "gen" / "g.py").write_text(VULN)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "gen")
    assert cli.main(["check", str(repo), "--base", "main", "--threshold", "0.3"]) == 0


def test_symlink_outside_root_is_skipped(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "v.py").write_text(VULN)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "ok.py").write_text(SAFE)
    (proj / "link.py").symlink_to(outside / "v.py")
    assert cli.main(["check", str(proj), "--threshold", "0.3"]) == 0


def test_unexpected_exception_exits_2(monkeypatch, tmp_path: Path) -> None:
    def boom(*_a, **_k):
        raise ValueError("boom")

    monkeypatch.setattr(cli, "run_check", boom)
    assert cli.main(["check", str(tmp_path)]) == 2


def test_examples_and_vendored_excluded_by_default(tmp_path: Path, capsys) -> None:
    for d in ("examples", "vendor"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "v.py").write_text(VULN)
    (tmp_path / "app").mkdir()
    # Banner alone is not enough (first-party files carry licences too): vendored = banner + minified.
    (tmp_path / "app" / "lib.js").write_text(
        "/*! jQuery v1 | (c) x */\n" + "var a=1;" * 200 + "exec(a + b);\n"
    )
    (tmp_path / "ok.py").write_text(SAFE)
    args = ["check", str(tmp_path), "--threshold", "0.3", "--format", "json"]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["findings"] == []
    assert cli.main([*args, "--include-tests"]) == 1  # examples/ opt-in; vendor/ never scanned


@pytest.mark.parametrize(
    ("rel", "expected"),
    [("examples/a.py", True), ("docs/x/a.py", True), ("sample/views.py", True),
     ("src/docs/a.py", False), ("src/sample/views.py", False), ("src/a.py", False),
     ("a/examples.py", False), ("examples.py", False)],
)  # fmt: skip
def test_is_nonprod_path(rel: str, expected: bool) -> None:
    assert cli.is_nonprod_path(rel) is expected


def test_text_hides_quiet_rows_and_says_nothing_risky(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "ok.py").write_text(SAFE)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(SAFE)
    assert cli.main(["check", str(tmp_path), "--no-cache"]) == 0
    out = capsys.readouterr().out
    assert "No risky changes found (" in out
    assert "1 files excluded as tests/examples (use --include-tests to scan them)" in out
    assert "Worth a look" not in out  # nothing has signals
    assert cli.main(["check", str(tmp_path), "--no-cache", "--all"]) == 0
    assert "Worth a look:" in capsys.readouterr().out


@pytest.mark.parametrize("fmt", ["text", "json", "sarif"])
def test_check_fails_and_names_files_it_could_not_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    (tmp_path / "broken.py").write_text(
        "import hashlib\n\ndef a(d):\n    return hashlib.md5(d).hexdigest()\n"
    )

    def crash(*_args: object) -> None:
        raise KeyError("detector bug")

    monkeypatch.setattr(PatchGenerator, "_generate", crash)
    assert cli.main(["check", str(tmp_path), "--format", fmt, "--no-cache"]) == cli.EXIT_ERROR
    out = capsys.readouterr().out
    assert "broken.py" in out and "detector bug" in out
    if fmt == "json":
        assert [f["file"] for f in json.loads(out)["failed_files"]] == ["broken.py"]
    if fmt == "sarif":
        assert json.loads(out)["runs"][0]["invocations"][0]["executionSuccessful"] is False


def test_check_offers_a_verified_patch_for_a_bom_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bom.py").write_bytes(
        b"\xef\xbb\xbfimport hashlib\r\n\r\ndef a(d):\r\n    return hashlib.md5(d).hexdigest()\r\n"
    )
    cli.main(["check", str(tmp_path), "--format", "json", "--no-cache"])
    found = json.loads(capsys.readouterr().out)["findings"]
    assert [p["verified"] for f in found for p in f["patches"]] == [True]


@pytest.mark.parametrize(
    "command",
    [
        ["insights"],
        ["insights", "--format", "json"],
        ["insights", "--format", "sarif"],
        ["deadcode"],
        ["deadcode", "--format", "json"],
        ["impact"],
        ["impact", "--format", "json"],
    ],
)
def test_insight_commands_fail_and_name_unscanned_files(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    (tmp_path / "broken.py").write_text(SAFE)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    for step in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *step], check=True)

    def crash(_path: str) -> None:
        raise KeyError("parser bug")

    monkeypatch.setattr(get_parser(), "parse_file", crash)
    args = [command[0], str(tmp_path), *command[1:]]
    args += ["--base", "HEAD"] if command[0] == "impact" else []
    assert cli.main(args) == cli.EXIT_ERROR
    out = capsys.readouterr().out
    assert "broken.py" in out and "parser bug" in out
    if "json" in command:
        assert json.loads(out)["failed_files"][0]["file"] == "broken.py"
        if command[0] == "impact":
            assert json.loads(out)["run_all"] is True


def test_impact_list_runs_everything_when_a_file_was_not_scanned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "broken.py").write_text(SAFE)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    for step in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *step], check=True)

    def crash(_path: str) -> None:
        raise KeyError("parser bug")

    monkeypatch.setattr(get_parser(), "parse_file", crash)
    argv = ["impact", str(tmp_path), "--base", "HEAD", "--format", "list", "--fail-safe"]
    assert cli.main(argv) == cli.EXIT_ERROR
    out = capsys.readouterr()
    assert out.out.strip() == "ALL" and "broken.py" in out.err


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
@pytest.mark.parametrize("command", ["check", "insights", "deadcode", "impact"])
def test_unreadable_file_fails_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    (tmp_path / "ok.py").write_text(SAFE)
    locked = tmp_path / "locked.py"
    locked.write_text(SAFE)
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    for step in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *step], check=True)
    locked.chmod(0)
    args = [command, str(tmp_path), "--format", "json"]
    args += ["--base", "HEAD"] if command == "impact" else []
    args += ["--no-cache"] if command == "check" else []
    try:
        assert cli.main(args) == cli.EXIT_ERROR
    finally:
        locked.chmod(0o644)
    out = json.loads(capsys.readouterr().out)
    assert [f["file"] for f in out["failed_files"]] == ["locked.py"]
    if command == "impact":
        assert out["run_all"] is True
