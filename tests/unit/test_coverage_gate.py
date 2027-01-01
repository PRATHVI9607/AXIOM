"""scripts/coverage_gate.py: fails on a low, missing or branch-less module."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("gate", ROOT / "scripts" / "coverage_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(tmp_path, gate, branch=True, **change):
    files = {n: {"summary": {"percent_covered": 100.0}} for n in gate.MINIMUM}
    for name, value in change.items():
        path = next(n for n in gate.MINIMUM if n.endswith(f"/{name}.py"))
        if value is None:
            del files[path]
        else:
            files[path] = {"summary": {"percent_covered": value}}
    out = tmp_path / "c.json"
    out.write_text(json.dumps({"meta": {"branch_coverage": branch}, "files": files}))
    return str(out)


def test_gate(gate, tmp_path, capsys):
    assert gate.main(_report(tmp_path, gate)) == 0
    assert gate.main(_report(tmp_path, gate, branch=False)) == 1
    assert gate.main(_report(tmp_path, gate, auth=93.9)) == 1
    assert "axiom/api/auth.py: 93.9% < 94%" in capsys.readouterr().out
    assert gate.main(_report(tmp_path, gate, security=None)) == 1


def test_gated_modules_exist(gate):
    assert all((ROOT / name).is_file() for name in gate.MINIMUM)
