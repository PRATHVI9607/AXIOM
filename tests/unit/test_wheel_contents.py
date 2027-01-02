"""Build the wheel and assert runtime data files (migrations, weights, eBPF source) ship in it."""

from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytest.importorskip("build")
pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[2]


def _written_by_a_build() -> dict[Path, int]:
    """What a build in the checkout would write, with modification times."""
    found = [p for d in (ROOT / "build", *ROOT.glob("*.egg-info")) for p in (d, *d.rglob("*"))]
    return {p: p.stat().st_mtime_ns for p in found if p.exists()}


def _build(work: Path) -> Path:
    """Build the wheel from a copy of the source: setuptools writes build/ and egg-info there."""
    skip = shutil.ignore_patterns(".*", "node_modules", "build", "*.egg-info", "__pycache__")
    shutil.copytree(ROOT, work / "src", ignore=skip, symlinks=True)
    subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "-o", str(work), str(work / "src")],
        check=True,
        capture_output=True,
        timeout=600,
    )
    return next(work.glob("loki_axiom-*.whl"))


def test_wheel_ships_runtime_data(tmp_path: Path) -> None:
    before = _written_by_a_build()
    with ThreadPoolExecutor() as pool:  # parallel test runs share the checkout
        wheel, other = pool.map(_build, (tmp_path / "a", tmp_path / "b"))
    assert other.is_file()
    assert _written_by_a_build() == before, "the build wrote into the checkout"
    names = set(zipfile.ZipFile(wheel).namelist())
    required = {
        "axiom/migrations/env.py",
        "axiom/migrations/script.py.mako",
        "axiom/ebpf/syscall_tracer.bpf.c",
        "axiom/cli.py",
        "axiom/recorder/axiom_calls.py",
        "axiom/recorder/axiom_break.py",
    }
    assert required <= names, required - names
    assert any(n.startswith("axiom/migrations/versions/0001") for n in names)
    assert not any(n.startswith(("tests/", "axiom-action/", "dashboard/")) for n in names)
    assert any(n.endswith("entry_points.txt") for n in names)
