"""`axiom break`: one function fails in a copy of the project, and what fails with it is reported."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from axiom import cli
from axiom.services import break_run

pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="needs sys.monitoring")
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
APP = """\
import threading


def target():
    return 1


def first():
    return target()


def second():
    return target()


def copes():
    try:
        return target()
    except Exception:
        return 0


def above_copes():
    return copes()


def untested():
    return target()


def threaded():
    out = []

    def work():
        out.append(target())

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    return out


def unrelated():
    return 2


class Cart:
    def total(self):
        return unrelated()


def total():
    return 3
"""
TESTS = """\
import pathlib

import app


def test_two():
    app.first()
    app.second()


def test_copes():
    assert app.above_copes() in (0, 1)


def test_always_fails():
    app.target()
    assert app.unrelated() == 5


def test_writes():
    pathlib.Path("app.py").write_text("broken(")
    app.total()
"""


def project(tmp_path: Path, **files: str) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    for name, text in {"app": APP, "test_app": TESTS, **files}.items():
        (root / f"{name}.py").write_text(text, encoding="utf-8")
    return root


def files_of(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


def broken(
    root: Path, capsys: pytest.CaptureFixture[str], name: str, command: list[str] | None = None
) -> dict[str, Any]:
    capsys.readouterr()
    args = ["break", name, str(root), "--format", "json", "--", *(command or PYTEST)]
    assert cli.main(args) == 0, capsys.readouterr().err
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


def names(rows: list[dict[str, Any]]) -> set[str]:
    return {r["function"] for r in rows}


def test_it_tells_what_breaks_what_copes_and_what_is_only_possible(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    before = files_of(root)
    out = broken(root, capsys, "app.py::target")
    # `second` comes after the failure in its test: only a further round reaches it
    assert names(out["breaks"]) == {"first", "second"}
    assert names(out["copes"]) == {"copes", "above_copes"}
    assert {"untested"} <= names(out["possible"]) and out["complete"]
    assert "unrelated" not in names(out["breaks"] + out["copes"] + out["possible"])
    assert out["tests_run"] == 3
    # the test that fails anyway is not blamed on the function
    assert out["tests_failed"] == ["test_app.py::test_two"]
    assert files_of(root) == before, "the user's project was touched"


def test_the_text_says_that_nothing_was_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    assert cli.main(["break", "target", str(root), "--", *PYTEST]) == 0
    text = capsys.readouterr().out
    assert "Your files were not changed" in text and "app.py:8 first" in text


def test_a_caller_waiting_for_another_thread_had_its_turn(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checks = "import app\n\n\ndef test_it():\n    app.threaded()\n"
    out = broken(project(tmp_path, test_app=checks), capsys, "target")
    assert names(out["breaks"]) == {"threaded.work"}  # the thread dies, the caller goes on
    assert names(out["copes"]) == {"threaded"}


def test_an_installed_project_is_imported_from_the_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An editable install puts the original's folder on the import path."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "app.py").write_text(APP)
    (root / "tests" / "test_app.py").write_text(TESTS.replace('"app.py"', '"src/app.py"'))
    monkeypatch.setenv("PYTHONPATH", str(root / "src"))
    before = files_of(root)
    out = broken(root, capsys, "src/app.py::target", [*PYTEST, str(root / "tests")])
    assert names(out["breaks"]) == {"first", "second"}
    assert files_of(root) == before


def test_code_loaded_from_the_original_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    (root / "test_app.py").write_text(
        f"import sys\nsys.path.insert(0, {str(root)!r})\nsys.modules.pop('app', None)\n"
        "import app\n\n\ndef test_it():\n    app.first()\n"
    )
    assert cli.main(["break", "target", str(root), "--", *PYTEST]) == 2
    assert "import the original project" in capsys.readouterr().err


def test_links_cannot_lead_back_to_the_original(tmp_path: Path) -> None:
    root = project(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "data.txt").write_text("keep")
    (root / "near.py").symlink_to("app.py")
    (root / "absolute.py").symlink_to(root / "app.py")
    (root / "far").symlink_to(outside)
    (root / "far.txt").symlink_to("../outside/data.txt")
    (root / "gone").symlink_to("nowhere")
    into = tmp_path / "copies"
    into.mkdir()
    copy = break_run.copy_project(root, into)
    for name in ("near.py", "absolute.py"):
        (copy / name).write_text("changed")
    for name in ("far/data.txt", "far.txt"):
        assert (copy / name).read_text() == "keep"
        (copy / name).write_text("changed")
    assert (root / "app.py").read_text() == APP
    assert (outside / "data.txt").read_text() == "keep"


HANGS = """\
import os, time
import app


def test_it():
    {first}
    try:
        app.copes() and app.second()
    except Exception:
        open(os.environ["PID_FILE"], "w").write(str(os.getpid()))
        time.sleep(600)
"""


@pytest.mark.parametrize("later", [False, True])
def test_a_suite_that_hangs_is_stopped_and_never_read_as_nothing_breaks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, later: bool
) -> None:
    monkeypatch.setattr(break_run, "MIN_TIMEOUT", 3.0)
    monkeypatch.setenv("PID_FILE", str(tmp_path / "pid"))
    real = break_run._run

    def quick(*a: Any) -> Any:
        return real(*a[:-1], min(a[-1], 5.0) if a[-1] else 0)

    monkeypatch.setattr(break_run, "_run", quick)
    # later: the first round ends at `first`, the second gets as far as the hanging part
    checks = HANGS.format(first="app.first()" if later else "pass")
    if not later:
        checks = checks.replace("app.copes() and ", "")
    root = project(tmp_path, test_app=checks)
    if later:
        assert cli.main(["break", "target", str(root), "--", *PYTEST]) == 0
        text = capsys.readouterr().out
        assert text.index("INCOMPLETE: the tests hung") < text.index("Breaks with it")
        assert "first" in text
    else:
        assert cli.main(["break", "target", str(root), "--", *PYTEST]) == 2
        got = capsys.readouterr()
        assert "nothing was seen" in got.err and not got.out
    with pytest.raises(ProcessLookupError):
        os.kill(int((tmp_path / "pid").read_text()), 0)


@pytest.mark.parametrize(
    ("name", "command", "message"),
    [
        ("target", [], "give the test command"),
        ("app.py::gone", PYTEST, "no Python function"),
        ("total", PYTEST, "(Cart.total), app.py:"),
        ("untested", PYTEST, "no test runs this function"),
        ("target", ["no-such-command-here"], "cannot run"),
        ("target", [*PYTEST, "--no-such-option"], "exited with 4"),
    ],
)
def test_it_says_why_it_cannot_tell(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, command: list[str], message: str
) -> None:
    root = project(tmp_path)
    rest = ["--", *command] if command else []
    assert cli.main(["break", name, str(root), *rest]) == 2
    assert message in capsys.readouterr().err


def test_a_line_names_the_innermost_function_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    line = APP.splitlines().index("def target():") + 2
    assert broken(root, capsys, f"app.py:{line}")["target"] == "app.py::target"


def test_sigterm_stops_the_tests_and_removes_the_copies(tmp_path: Path) -> None:
    checks = (
        "import os, time\nimport app\n\n\ndef test_it():\n    app.target()\n"
        "    open(os.environ['PID_FILE'], 'w').write(str(os.getpid()))\n    time.sleep(600)\n"
    )
    root = project(tmp_path, test_app=checks)
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    pid = tmp_path / "pid"
    env = {**os.environ, "PID_FILE": str(pid), "TMPDIR": str(temporary)}
    command = [sys.executable, "-m", "axiom.cli", "break", "target", str(root), "--", *PYTEST]
    child = subprocess.Popen(command, env=env, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 30
    while not (pid.exists() and pid.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    child.terminate()
    assert child.wait(20) == 143
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
    assert not list(temporary.iterdir())
