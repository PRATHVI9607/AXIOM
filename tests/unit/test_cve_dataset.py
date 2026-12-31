# Tests for the CVE dataset builder (no network).
"""OSV parsing, hunk-to-function labelling, hardened git and resume."""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build = _load("build_cve_dataset")

SHA, SHA2 = "a" * 40, "b" * 40


def test_parse_record_prefers_git_ranges_and_falls_back_to_commit_links() -> None:
    ref = {"type": "WEB", "url": f"https://github.com/O/R/commit/{SHA2}"}
    git = {
        "type": "GIT",
        "repo": "https://github.com/Own/Repo.git",
        "events": [{"introduced": "0"}, {"fixed": SHA}],
    }
    rec = {"id": "PYSEC-1", "affected": [{"ranges": [git]}], "references": [ref]}
    assert build.parse_record(rec) == [("own/repo", SHA)]
    assert build.parse_record({"id": "GHSA-1", "references": [ref, ref]}) == [("o/r", SHA2)]
    assert build.parse_record({**rec, "withdrawn": "2020-01-01"}) == []
    assert build.parse_record({**rec, "id": "MAL-2024-1"}) == []
    other = {"id": "GHSA-2", "references": [{"url": "https://gitlab.com/o/r/commit/" + SHA}]}
    assert build.parse_record(other) == []


def test_collect_advisories_merges_aliases_of_one_commit() -> None:
    ref = {"url": f"https://github.com/o/r/commit/{SHA}"}
    cwe = {"cwe_ids": ["CWE-79"]}
    got = build.collect_advisories(
        [
            {"id": "GHSA-1", "database_specific": cwe, "references": [ref]},
            {"id": "PYSEC-1", "references": [ref]},
        ]
    )
    assert got == {"o/r": {SHA: {"ids": {"GHSA-1", "PYSEC-1"}, "cwe": {"CWE-79"}}}}


def test_parse_diff_reads_old_side_hunks_only() -> None:
    diff = "\n".join(
        [
            "diff --git a/x.py b/x.py",
            "--- a/x.py",
            "+++ b/x.py",
            "@@ -3 +3 @@ def f():",
            "--- a/not/a/header",
            "+y",
            "@@ -9,0 +10,2 @@",
            "+z",
            "diff --git a/new.py b/new.py",
            "--- /dev/null",
            "+++ b/new.py",
            "@@ -0,0 +1 @@",
            "+n",
        ]
    )
    assert build.parse_diff(diff) == {"x.py": [(3, 1), (9, 0)]}


def test_label_functions_picks_the_innermost_touched_function() -> None:
    spans = [(1, 20), (5, 8), (30, 35)]
    assert build.label_functions(spans, [(6, 1)]) == {1}
    assert build.label_functions(spans, [(8, 3)]) == {0, 1}
    assert build.label_functions(spans, [(31, 0)]) == {2}  # insertion inside
    assert build.label_functions(spans, [(35, 0), (25, 2)]) == set()  # after the end / outside


def test_wanted_drops_tests_vendored_and_minified() -> None:
    assert build.wanted("pkg/app.py") and build.wanted("src/a.tsx")
    assert not build.wanted("tests/test_app.py")
    assert not build.wanted("node_modules/x/index.js")
    assert not build.wanted("static/lib.min.js")
    assert not build.wanted("README.md")


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_snapshot_sample_labels_the_prefix_version(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        cmd = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    app = tmp_path / "app.py"
    app.write_text("def safe():\n    return 1\n\n\ndef run(x):\n    return eval(x)\n")
    git("add", "."), git("commit", "-qm", "v")
    app.write_text("def safe():\n    return 1\n\n\ndef run(x):\n    return int(x)\n")
    git("commit", "-qam", "fix")
    res = build.snapshot_sample(tmp_path / ".git", git("rev-parse", "HEAD"), 10, {})
    assert res is not None
    assert res == {"files": 1, "functions": 2, "positives": 1}
    # a snapshot over the file limit is skipped, never thinned
    assert build.snapshot_sample(tmp_path / ".git", git("rev-parse", "HEAD"), 0, {}) is None


def _repo(path: Path) -> Callable[..., str]:
    """A new git repository at ``path``; returns a function running git in it."""

    def git(*args: str) -> str:
        cmd = ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@t", *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()

    path.mkdir(exist_ok=True)
    git("init", "-q")
    return git


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_fetch_leaves_out_large_blobs_and_still_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build, "MAX_FILE_BYTES", 2000)
    monkeypatch.setattr(build, "GIT_CONFIG", (*build.GIT_CONFIG, "protocol.file.allow=always"))
    git = _repo(tmp_path / "src")
    git("config", "uploadpack.allowFilter", "true")
    app, big = tmp_path / "src" / "app.py", tmp_path / "src" / "big.py"
    app.write_text("def run(x):\n    return eval(x)\n")
    big.write_text("#" * 5000)
    git("add", "."), git("commit", "-qm", "v")
    app.write_text("def run(x):\n    return int(x)\n")
    big.write_text("@" * 5000)
    git("commit", "-qam", "fix")
    sha, blob = git("rev-parse", "HEAD"), git("rev-parse", "HEAD:big.py")
    bare = tmp_path / "bare"
    bare.mkdir()
    build._git(bare, "init", "--bare", "-q")
    build.fetch_commit(bare, f"file://{tmp_path / 'src'}", sha)
    assert blob not in build._blob_sizes(bare, [blob])
    res = build.snapshot_sample(bare, sha, 10, {})
    assert res == {"files": 1, "functions": 1, "positives": 1}


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_read_blobs_yields_none_for_missing_and_non_blob_objects(tmp_path: Path) -> None:
    git = _repo(tmp_path)
    (tmp_path / "a.py").write_text("x = 1\n")
    git("add", "."), git("commit", "-qm", "v")
    blob, tree = git("rev-parse", "HEAD:a.py"), git("rev-parse", "HEAD^{tree}")
    got = list(build._read_blobs(tmp_path / ".git", [blob, "1" * 40, tree, blob]))
    assert got == [b"x = 1\n", None, None, b"x = 1\n"]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_fetch_aborts_when_the_repository_outgrows_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build, "GIT_CONFIG", (*build.GIT_CONFIG, "protocol.file.allow=always"))
    git = _repo(tmp_path / "src")
    (tmp_path / "src" / "a.py").write_text("x = 1\n")
    git("add", "."), git("commit", "-qm", "v")
    bare = tmp_path / "bare"
    bare.mkdir()
    build._git(bare, "init", "--bare", "-q")
    url, sha = f"file://{tmp_path / 'src'}", git("rev-parse", "HEAD")
    build.fetch_commit(bare, url, sha)
    monkeypatch.setattr(build, "MAX_REPO_BYTES", 100)
    with pytest.raises(build.RepoTooLarge):
        build.fetch_commit(bare, url, sha)


def test_an_oversized_repo_is_abandoned_and_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def huge(repo_dir: Path, url: str, sha: str) -> None:
        calls.append(sha)
        raise build.RepoTooLarge("too big")

    monkeypatch.setattr(build, "fetch_commit", huge)
    (tmp_path / "samples").mkdir()
    fixes: list[tuple[str, list[str], list[str]]] = [(SHA, [], []), (SHA2, [], [])]
    for _ in range(2):
        assert build.process_repo("o/r", "npm", fixes, tmp_path, 10) == []
    assert calls == [SHA]


def test_download_uses_a_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as z:
        z.writestr("GHSA-1.json", json.dumps({"id": "GHSA-1"}))
    seen = {}

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        seen["timeout"] = timeout
        return io.BytesIO(payload.getvalue())

    monkeypatch.setattr(build.urllib.request, "urlopen", urlopen)
    assert list(build.load_records("npm", tmp_path)) == [{"id": "GHSA-1"}]
    assert seen == {"timeout": 60}


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_git_ignores_user_config_and_other_protocols(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".gitconfig").write_text(
        '[credential]\n helper = store\n[url "file:///x/"]\n insteadOf = https://github.com/\n'
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.hooksPath'='/x'")
    _repo(tmp_path / "r")
    repo_dir = tmp_path / "r" / ".git"
    seen = build._git(repo_dir, "config", "--list").decode().splitlines()
    assert "credential.helper=store" not in seen
    assert not any("insteadof" in line or "hookspath" in line for line in seen)
    with pytest.raises(subprocess.CalledProcessError):
        build._git(repo_dir, "ls-remote", f"file://{tmp_path / 'r'}")


def test_a_failed_fetch_is_retried_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def offline(repo_dir: Path, url: str, sha: str) -> None:
        calls.append(sha)
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(build, "fetch_commit", offline)
    (tmp_path / "samples").mkdir()
    for _ in range(2):
        assert build.process_repo("o/r", "npm", [(SHA, [], [])], tmp_path, 10) == []
    assert calls == [SHA, SHA]
    monkeypatch.setattr(build, "fetch_commit", lambda *a: None)
    monkeypatch.setattr(build, "snapshot_sample", lambda *a: calls.append("ok"))
    for _ in range(2):
        build.process_repo("o/r", "npm", [(SHA, [], [])], tmp_path, 10)
    assert calls == [SHA, SHA, "ok"]


def test_default_output_is_in_the_system_temp_directory() -> None:
    assert Path(tempfile.gettempdir()) / "axiom-cve" == build.DEFAULT_OUT


@pytest.mark.parametrize("listed", ["PyGoat", "pygoat"])
def test_corpus_repos_are_excluded_whatever_their_case(
    listed: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = {f"owasp/{name}": {SHA: {"ids": {"A"}, "cwe": set()}} for name in ("PyGoat", "other")}
    monkeypatch.setattr(build, "load_records", lambda *_: [])
    monkeypatch.setattr(build, "collect_advisories", lambda _: repos)
    jobs = build.select_repos(tmp_path, 5, 5, {listed})
    assert [repo for repo, _, _ in jobs] == ["owasp/other"]


def test_resume_refuses_other_parameters(tmp_path: Path) -> None:
    build.check_params(tmp_path, {"commits": 2})
    build.check_params(tmp_path, {"commits": 2})
    with pytest.raises(SystemExit):
        build.check_params(tmp_path, {"commits": 4})


def test_repos_differing_only_after_a_dot_get_their_own_cache(tmp_path: Path) -> None:
    paths = {build.cache_path(tmp_path, r, ".json") for r in ("o/a", "o/a.js", "o/a.py")}
    assert len(paths) == 3


def test_manifest_is_valid_json(tmp_path: Path) -> None:
    rows = [{"repo": "b/b", "commit": SHA}, {"repo": "a/a", "commit": SHA}]
    build.write_manifest(tmp_path / "m.json", {"max_files": 1}, rows)
    got = json.loads((tmp_path / "m.json").read_text())
    assert [r["repo"] for r in got["samples"]] == ["a/a", "b/b"]
