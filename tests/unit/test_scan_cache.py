"""Tests for the scan cache and process pool: parity, hit/miss, invalidation, corruption, pruning."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from axiom import cli
from axiom.services import scan_cache as sc
from axiom.services.patch_service import PatchGenerator

FIXTURES = Path(__file__).parent.parent / "fixtures"


def _project(root: Path, n: int = 100) -> Path:
    for i in range(n):
        (root / f"m{i}.py").write_text(
            f"import os\n\n\ndef f{i}(x):\n    return g{i}(x)\n\n\n"
            f"def g{i}(x):\n    os.system('ls ' + x)\n    return f{(i + 1) % n}(x)\n"
        )
    return root


def _check(path: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    cli.main(["check", str(path), "--format", "json", "--include-tests", *flags])
    return capsys.readouterr().out


@pytest.fixture(autouse=True)
def cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    d = tmp_path / "cache"
    monkeypatch.setenv("AXIOM_CACHE_DIR", str(d))
    from axiom.core.config import environment_settings

    environment_settings.cache_clear()
    yield d
    environment_settings.cache_clear()


def test_jobs_parity_generated(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = _project(tmp_path)
    serial = _check(proj, capsys, "--jobs", "1", "--no-cache")
    assert _check(proj, capsys, "--jobs", "4", "--no-cache") == serial
    assert len(json.loads(serial)["findings"]) >= 100


def test_jobs_parity_fixtures(capsys: pytest.CaptureFixture[str]) -> None:
    a = _check(FIXTURES, capsys, "--jobs", "1", "--no-cache")
    assert _check(FIXTURES, capsys, "--jobs", "4", "--no-cache") == a
    assert _check(FIXTURES, capsys, "--jobs", "4") == a  # cold cache
    assert _check(FIXTURES, capsys, "--jobs", "4") == a  # warm cache


def test_cache_hit_identical_and_skips_parsing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = _project(tmp_path)
    calls: list[str] = []
    real = sc.scan_one
    monkeypatch.setattr(sc, "scan_one", lambda t: calls.append(t[0]) or real(t))
    cold = _check(proj, capsys, "--jobs", "1")
    assert len(calls) == 100
    calls.clear()
    assert _check(proj, capsys, "--jobs", "1") == cold
    assert calls == []


def test_content_change_invalidates_one_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_env: Path
) -> None:
    tasks = [(str(p), True, False) for p in sorted(_project(tmp_path, 5).glob("*.py"))]
    sc.scan_files(tasks, 1, cache_env)
    calls: list[str] = []
    real = sc.scan_one
    monkeypatch.setattr(sc, "scan_one", lambda t: calls.append(t[0]) or real(t))
    Path(tasks[2][0]).write_text("def other():\n    return 1\n")
    out = sc.scan_files(tasks, 1, cache_env)
    assert calls == [tasks[2][0]]
    assert [f.function_name for f in out[2][0]] == ["other"]


def test_rules_hash_change_invalidates_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_env: Path
) -> None:
    tasks = [(str(p), True, False) for p in sorted(_project(tmp_path, 4).glob("*.py"))]
    sc.scan_files(tasks, 1, cache_env)
    calls: list[str] = []
    real = sc.scan_one
    monkeypatch.setattr(sc, "scan_one", lambda t: calls.append(t[0]) or real(t))
    monkeypatch.setattr(sc, "rules_hash", lambda: "different-rules")
    sc.scan_files(tasks, 1, cache_env)
    assert len(calls) == 4


def test_corrupt_and_wrong_schema_entries_are_ignored(tmp_path: Path, cache_env: Path) -> None:
    tasks = [(str(p), True, False) for p in sorted(_project(tmp_path, 3).glob("*.py"))]
    good = sc.scan_files(tasks, 1, cache_env)
    entries = sorted(p for p in cache_env.glob("*/*"))
    assert len(entries) == 3
    entries[0].write_bytes(b"not zlib at all")
    entries[1].write_bytes(sc.zlib.compress(b'{"schema": 999, "functions": [], "patches": []}'))
    entries[2].write_bytes(sc.zlib.compress(b'{"schema": 1, "functions": [{"id": 1}]}'))
    again = sc.scan_files(tasks, 1, cache_env)
    assert [[f.id for f in fns] for fns, _ in again] == [[f.id for f in fns] for fns, _ in good]
    assert all(sc.zlib.decompress(p.read_bytes()) for p in cache_env.glob("*/*"))  # healed


def test_prune_removes_oldest_atime(tmp_path: Path) -> None:
    for i in range(5):
        p = tmp_path / f"{i:02x}" / f"k{i}"
        p.parent.mkdir()
        p.write_bytes(b"x" * 100)
        os.utime(p, (time.time() - 1000 + i, time.time()))
    assert sc.prune(tmp_path, limit=250) == 3
    assert sorted(p.name for p in tmp_path.glob("*/*")) == ["k3", "k4"]


def test_pool_failure_falls_back_to_serial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("no fork for you")

    monkeypatch.setattr(sc, "ProcessPoolExecutor", boom)
    tasks = [(str(p), False, False) for p in sorted(_project(tmp_path, 70).glob("*.py"))]
    assert len(sc.scan_files(tasks, 4, None)) == 70


def test_gitignored() -> None:
    assert ".axiom/" in (Path(__file__).parents[2] / ".gitignore").read_text().split()


def test_test_flag_is_part_of_cache_key(tmp_path: Path, cache_env: Path) -> None:
    """Regression: a cached test-file scan (creds skipped) must never serve the prod-file scan."""
    f = tmp_path / "app.py"
    f.write_text('def login():\n    password = "Zq8#vT2!pLm4xR9w"\n    return password\n')
    pats = [
        [c.pattern for c in sc.scan_files([(str(f), True, test)], 1, cache_env)[0][1]]
        for test in (False, True, False, True)
    ]
    assert "hardcoded_credentials" in pats[0] and pats[0] == pats[2]
    assert "hardcoded_credentials" not in pats[1] and pats[1] == pats[3]


def test_ai_options_are_part_of_cache_key(
    tmp_path: Path, cache_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: toggling LLM patches / property checks / model must not serve stale entries."""
    from axiom.core.config import environment_settings

    f = tmp_path / "a.py"
    f.write_text("def f():\n    return 1\n")
    keys = set()
    for env in (
        {},
        {"AXIOM_LLM_PATCHES": "1"},
        {"AXIOM_PROPERTY_CHECKS": "1"},
        {"AXIOM_LLM_PATCHES": "1", "AXIOM_LLM_PATCH_MODEL": "other"},
    ):
        for k in ("AXIOM_LLM_PATCHES", "AXIOM_PROPERTY_CHECKS", "AXIOM_LLM_PATCH_MODEL"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        environment_settings.cache_clear()
        keys.add(sc._key(str(f), False))
    assert len(keys) == 4


def test_crashed_patch_scan_is_not_cached_as_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_env: Path
) -> None:
    src = tmp_path / "w.py"
    src.write_text("import hashlib\n\ndef a(d):\n    return hashlib.md5(d).hexdigest()\n")
    tasks = [(str(src), True, False)]

    def crash(*_args: object) -> None:
        raise KeyError("detector bug")

    with monkeypatch.context() as broken:
        broken.setattr(PatchGenerator, "_generate", crash)
        [(functions, patches)] = sc.scan_files(tasks, 1, cache_env)
        assert "patch scan failed" in sc.scan_one(tasks[0])["warn"][0]
    assert functions and patches == []
    [(_, patches)] = sc.scan_files(tasks, 1, cache_env)
    assert [c.pattern for c in patches] == ["weak_hash"]


def test_rules_hash_covers_the_modules_the_rules_import() -> None:
    assert {"axiom.services.sink_models", "axiom.services.module_paths"} <= set(sc._RULE_MODULES)
