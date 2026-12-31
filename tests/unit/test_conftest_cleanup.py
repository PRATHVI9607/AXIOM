"""Regression: a pytest session must not leave its throwaway database directory behind."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def test_noop() -> None:
    """Target for the subprocess session below."""


def test_session_removes_its_temp_dir(tmp_path: Path) -> None:
    """Every run used to leak a `mkdtemp()` dir holding test.db into the (RAM-backed) /tmp."""
    tmp = tmp_path / "t"
    tmp.mkdir()
    env = {**os.environ, "TMPDIR": str(tmp)}
    env.pop("AXIOM_TEST_DATABASE_URL", None)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"{__file__}::test_noop"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    # pytest's own basetemp (pytest-of-<user>) keeps only its last 3 runs, so it is bounded.
    assert [p.name for p in tmp.iterdir() if not p.name.startswith("pytest-of-")] == []
