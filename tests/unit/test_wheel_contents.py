"""Build the wheel and assert runtime data files (migrations, weights, eBPF source) ship in it."""

from __future__ import annotations

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("build")
pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[2]


def test_wheel_ships_runtime_data(tmp_path: Path) -> None:
    subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "-o", str(tmp_path), str(ROOT)],
        check=True,
        capture_output=True,
        timeout=600,
    )
    wheel = next(tmp_path.glob("loki_axiom-*.whl"))
    names = set(zipfile.ZipFile(wheel).namelist())
    required = {
        "axiom/models/gnn_v1.npz",
        "axiom/migrations/env.py",
        "axiom/migrations/script.py.mako",
        "axiom/ebpf/syscall_tracer.bpf.c",
        "axiom/cli.py",
    }
    assert required <= names, required - names
    assert any(n.startswith("axiom/migrations/versions/0001") for n in names)
    assert not any(n.startswith(("tests/", "axiom-action/", "dashboard/")) for n in names)
    assert any(n.endswith("entry_points.txt") for n in names)
