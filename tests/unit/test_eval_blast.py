"""The fault-injection oracle of scripts/eval_blast.py on a small project with known answers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import write_files

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="needs sys.monitoring")

APP = """from contextlib import contextmanager


def target():
    return 1


def direct():
    return target()


def outer():
    return [direct() for _ in range(2)]


def rewraps():
    try:
        return direct()
    except Exception as exc:
        raise ValueError("other") from exc


def survives():
    try:
        return direct()
    except Exception:
        return 0


def above():
    return survives()


@contextmanager
def scope():
    yield


def uses_scope():
    with scope():
        target()


def runs(callback):
    return callback()
"""
TESTS = """import pytest
import app


@pytest.mark.parametrize("name", ["outer", "rewraps", "above", "uses_scope"])
def test_it(name):
    getattr(app, name)()


def test_callback():
    app.runs(lambda: app.direct())
"""


def _run(tmp_path, target=""):
    write_files(
        tmp_path, {"app.py": APP, "tests/test_app.py": TESTS, "tests/pytest.ini": "[pytest]\n"}
    )
    out = tmp_path / "out.json"
    env = {
        **os.environ, "PYTHONPATH": f"{ROOT / 'eval' / 'blast'}:{tmp_path}",
        "BLAST_ROOT": str(tmp_path), "BLAST_OUT": str(out), "BLAST_TARGET": target,
    }  # fmt: skip
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "fault_plugin"]
    done = subprocess.run([*cmd, "tests"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert out.exists(), done.stdout + done.stderr
    return json.loads(out.read_text())


def _names(keys):
    lines = APP.splitlines()
    out = set()
    for key in keys:
        n = int(key.rpartition(":")[2]) - 1
        while not lines[n].startswith("def "):
            n += 1 if lines[n].startswith("@") else -1
        out.add(lines[n].split()[1].partition("(")[0])
    return out


def test_only_functions_that_fail_because_of_the_target_count(tmp_path):
    line = APP.splitlines().index("def target():") + 1
    got = _run(tmp_path, f"app.py:{line}")
    # not `survives`/`above` (handled), `scope` (thrown into) or `runs` (linked by a test only)
    assert _names(got["broke"]) == {"target", "direct", "outer", "rewraps", "uses_scope"}
    assert got["hits"] >= 5


def test_recording_lists_what_each_test_ran(tmp_path):
    ran = _run(tmp_path)["tests/test_app.py::test_it[above]"]
    app = _names(k for k in ran if k.startswith("app.py"))
    assert app == {"above", "survives", "direct", "target"}
