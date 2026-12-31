"""A tiny git project whose tests were really run with per-test coverage."""

from __future__ import annotations

import sys
from pathlib import Path

from axiom import cli
from tests.conftest import write_files
from tests.unit.test_cli_insights import _git

SOURCE = """\
import json
import sys
from pathlib import Path

TABLE = json.loads((Path(__file__).parent / "ops.json").read_text())


def helper(x):
    return x + 1


def _op_double(x):
    y = x * 2
    return y


def dispatch(name, x):
    target = TABLE[name]  # from a data file: the static selector cannot know it
    return getattr(sys.modules[__name__], target)(x)


def _op_start(x):
    return 1


READY = _op_start(0)
"""
TESTS = """\
import pytest

from m import dispatch, helper


def test_direct():
    assert helper(1)


@pytest.mark.parametrize("x", [1, 2])
def test_dispatch(x):
    assert dispatch("double", x)


class TestStartup:
    def test_again(self):
        assert dispatch("start", 0)
"""
OPS = '{"double": "_op_double", "start": "_op_start"}\n'
FILES = {"m.py": SOURCE, "ops.json": OPS, "test_m.py": TESTS, ".gitignore": "__pycache__/\n"}


def recording_command(*extra: str) -> list[str]:
    """The pytest command that records which test ran which line."""
    cmd = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", "."]
    return [*cmd, "--cov=.", "--cov-context=test", "--cov-report=", *extra]


def record(root: Path, *extra: str) -> None:
    """`axiom impact --record-coverage` with the project's tests."""
    cli.record_coverage(root, root / ".coverage", recording_command(*extra))


def make_repo(root: Path, files: dict[str, str] = FILES) -> Path:
    """Commit `files` and record their tests' coverage."""
    write_files(root, files)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    record(root)
    return root
