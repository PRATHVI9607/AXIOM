"""`axiom record`: calls seen while tests run add callers, and rule out the ones they disprove."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from axiom import cli
from axiom.services import recorded_calls as rec
from axiom.services.predict_service import get_predictor

APP = """\
import contextlib


def target():
    return 1


def by_name(name):
    return globals()["".join(reversed(name))]()


def outer():
    return by_name("tegrat")


def guarded(go=False):
    if go:
        return target()


def rarely(go=False):
    if go:
        return target()


def untested():
    return target()


def through(go=False):
    return relay() if go else None


def relay():
    return target()


def numbers():
    yield target()


def consume():
    return list(numbers())


@contextlib.contextmanager
def opened():
    yield target()
"""
TESTS = """\
import pytest

import app


@pytest.mark.parametrize("n", range(4))
def test_all(n):
    app.target(), app.guarded(), app.through(), app.outer(), app.consume()


def test_rare():
    app.target(), app.rarely()


def test_wrong():
    assert app.target() == 2
"""
needs_monitoring = pytest.mark.skipif(
    sys.version_info < (3, 12), reason="the plugin needs sys.monitoring"
)
PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]


def project(tmp_path: Path, **files: str) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    for name, text in {"app": APP, "test_app": TESTS, **files}.items():
        (root / f"{name}.py").write_text(text, encoding="utf-8")
    return root


def callers(root: Path, name: str = "target") -> set[str]:
    """Product functions in the blast radius of `name`, with the project's recording."""
    functions, graph = cli.load_project(root)
    rec.attach(graph, functions, str(root))
    fid = next(f.id for f in functions if f.function_name == name)
    found = get_predictor().predict_blast_radius(graph, fid, top_k=100)
    return {r["function_name"] for r in found if not r["function_name"].startswith("test_")}


STATIC = {"guarded", "rarely", "untested", "through", "relay", "numbers", "consume", "opened"}


@needs_monitoring
def test_a_recording_adds_what_ran_and_rules_out_what_never_did(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    assert callers(root) == STATIC  # the name is built at run time: the source does not show it
    assert cli.main(["record", str(root), "--", *PYTEST]) == 0  # one test fails: still recorded
    assert "recorded:" in capsys.readouterr().out
    # `rarely` shared one test only, and `relay` and `untested` never ran: no evidence against them
    assert callers(root) == STATIC - {"guarded", "through"} | {"by_name", "outer"}


@needs_monitoring
def test_an_edit_ends_the_evidence_against_a_caller(tmp_path: Path) -> None:
    root = project(tmp_path)
    assert cli.main(["record", str(root), "--", *PYTEST]) == 0
    app = root / "app.py"
    app.write_text(
        "# moved down\n\n" + APP.replace("if go:\n        return target()", "return target()", 1)
    )
    assert "guarded" in callers(root)  # edited itself
    assert "through" not in callers(root)  # its code and the way to the target are unchanged
    app.write_text(APP.replace("def relay():\n", "def relay():\n    print()\n"))
    found = callers(root)
    assert "through" in found and "guarded" not in found  # it reaches the target by edited code


@needs_monitoring
def test_the_path_to_a_recorded_caller_is_a_real_chain(tmp_path: Path) -> None:
    root = project(tmp_path)
    assert cli.main(["record", str(root), "--", *PYTEST]) == 0
    functions, graph = cli.load_project(root)
    rec.attach(graph, functions, str(root))
    fid = next(f.id for f in functions if f.function_name == "target")
    found = {r["function_name"]: r for r in get_predictor().predict_blast_radius(graph, fid, 100)}
    assert found["outer"]["failure_path"] == ["target", "by_name", "outer"]


@needs_monitoring
def test_recording_does_not_change_the_tests_it_watches(tmp_path: Path) -> None:
    """A frame kept by the recorder kept the caller's objects alive (a flask test saw it)."""
    checks = """\
import gc, weakref
import app

class Thing: pass

def make():
    thing = Thing()
    app.target()
    return weakref.ref(thing)

def test_freed():
    gc.disable()
    assert make()() is None
    gc.enable()
"""
    root = project(tmp_path, test_app=checks)
    (tmp_path / "out").mkdir()
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(rec.__file__).parents[1] / "recorder"),
        "AXIOM_CALLS_ROOT": str(root),
        "AXIOM_CALLS_OUT": str(tmp_path / "out" / "calls"),
    }
    watched = subprocess.run([*PYTEST, "-p", rec.PLUGIN], cwd=root, env=env, capture_output=True)
    assert watched.returncode == 0, watched.stdout.decode() + watched.stderr.decode()


@needs_monitoring
def test_a_pytest_started_by_a_test_does_not_stop_the_recording(tmp_path: Path) -> None:
    inner = """\
import pytest
import app

pytest_plugins = "pytester"

def test_inner(pytester):
    pytester.makepyfile("def test_x(): pass")
    assert pytester.runpytest_inprocess("-p", "no:cacheprovider").ret == 0

def test_after():
    app.outer()
"""
    root = project(tmp_path, test_app=inner)
    assert cli.main(["record", str(root), "--", *PYTEST]) == 0
    assert "outer" in callers(root)


THREADS = """\
import threading


def target():
    return 1


def work():
    target()


def waits():
    thread = threading.Thread(target=work)
    thread.start()
    thread.join()


def maybe(go=False):
    if go:
        target()
"""


@needs_monitoring
def test_a_caller_waiting_for_another_thread_is_seen(tmp_path: Path) -> None:
    """A test client runs the app in a thread: its callers were ruled out (starlette)."""
    checks = """\
import pytest
import app

@pytest.mark.parametrize("n", range(4))
def test_it(n):
    app.waits(), app.maybe()
"""
    root = project(tmp_path, app=THREADS, test_app=checks)
    assert cli.main(["record", str(root), "--", *PYTEST]) == 0
    assert callers(root) == {"work", "waits"}  # `maybe` ran as often, and never led there


@needs_monitoring
def test_a_stack_that_leads_to_no_test_rules_nobody_out(tmp_path: Path) -> None:
    """Nobody waits for this thread, so nothing tells who made it work."""
    checks = """\
import pytest
import app

@pytest.mark.parametrize("n", range(4))
def test_it(n):
    app.maybe()
"""
    plugin = """\
import threading
import app

go, done = threading.Semaphore(0), threading.Semaphore(0)

def loop():
    while go.acquire():
        app.work()
        done.release()

def pytest_sessionstart():
    threading.Thread(target=loop, daemon=True).start()

def pytest_runtest_teardown():
    go.release()
    done.acquire()
"""
    root = project(tmp_path, app=THREADS, test_app=checks, plug=plugin)
    assert cli.main(["record", str(root), "--", *PYTEST, "-p", "plug"]) == 0
    assert {"maybe", "work", "waits"} <= callers(root)


def raw(
    *functions: tuple[str, list[int]], pairs: list[list[int]], tests: int = 5
) -> dict[str, Any]:
    seen = [[name, ran, True] for name, ran in functions]
    return {"tests": tests, "functions": seen, "callers": pairs, "above": pairs}


def line(name: str) -> str:
    at = APP.splitlines().index(next(x for x in APP.splitlines() if x.startswith(f"def {name}(")))
    return f"app.py:{at + 1}"


def test_processes_are_merged_and_their_tests_kept_apart(tmp_path: Path) -> None:
    """Test 1 of one worker is not test 1 of another, so they are no shared test."""
    root = project(tmp_path)
    functions, _ = cli.load_project(root)
    both = [
        raw((line("target"), [1, 2, 3]), (line("outer"), [1]), pairs=[[1, 0]]),
        raw((line("guarded"), [1, 2, 3]), ("app.py:999", [1]), ("gone.py:1", []), pairs=[[1, 0]]),
    ]
    found = rec.match(rec.merge(both, functions, str(root)).encode(), functions, str(root))
    ids = {f.function_name: f.id for f in functions}
    assert found.above == found.callers == {ids["target"]: {ids["outer"]}}
    assert not found.rules_out(ids["guarded"], ids["target"])
    assert not found.rules_out(ids["untested"], ids["target"])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{}",
        '{"version":99,"functions":[]}',
        '{"version":2,"functions":[["app.py","target",0]]}',
        '{"version":2,"functions":[["app.py","target",0,"x",[],[7],[],true]]}',
        '{"version":2,"functions":[["app.py","target",0,"x",[],[-1],[],true]]}',
        '{"version":2,"functions":[["app.py","target",0,"x",[],["a"],[],true]]}',
        '{"version":2,"functions":[[[],"target",0,"x",[],[],[],true]]}',
        "[" * 100_000,
        "\xff",
    ],
)
def test_a_damaged_recording_is_not_used(
    tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    root = project(tmp_path)
    (root / ".axiom").mkdir()
    (root / rec.NAME).write_text(text, encoding="latin-1")
    assert callers(root) == STATIC
    assert "not used" in caplog.text


def test_a_test_number_that_is_no_number_is_refused(tmp_path: Path) -> None:
    root = project(tmp_path)
    functions, _ = cli.load_project(root)
    body = next(f.content_hash for f in functions if f.function_name == "target")
    for bad in ("Infinity", "NaN", '"x"', "null", "[]"):
        text = f'{{"version":2,"functions":[["app.py","target",0,"{body}",[{bad}],[],[],true]]}}'
        with pytest.raises(ValueError):
            rec.match(text.encode(), functions, str(root))


def test_a_recording_is_never_read_or_written_through_a_link(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = project(tmp_path)
    functions, graph = cli.load_project(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "calls.json").write_text(rec.merge([], functions, str(root)), encoding="utf-8")
    (root / ".axiom").symlink_to(outside)
    rec.attach(graph, functions, str(root))
    assert graph.observed is None
    if sys.version_info >= (3, 12):
        before = (outside / "calls.json").read_bytes()
        assert cli.main(["record", str(root), "--", *PYTEST]) == 2
        assert "is a link" in capsys.readouterr().err
        assert (outside / "calls.json").read_bytes() == before


def test_a_new_recording_replaces_the_one_in_use(tmp_path: Path) -> None:
    root = project(tmp_path)
    functions, graph = cli.load_project(root)
    (root / ".axiom").mkdir()
    fid = next(f.id for f in functions if f.function_name == "target")

    def listed(raws: list[dict[str, Any]]) -> set[str]:
        (root / rec.NAME).write_text(rec.merge(raws, functions, str(root)), encoding="utf-8")
        rec.attach(graph, functions, str(root))
        found = get_predictor().predict_blast_radius(graph, fid, top_k=100)
        return {r["function_name"] for r in found}

    assert "outer" not in listed([])
    held = graph.observed
    rec.attach(graph, functions, str(root))
    assert graph.observed is held  # the same file is not parsed again
    seen = raw((line("target"), [1]), (line("outer"), [1]), pairs=[[1, 0]])
    assert "outer" in listed([seen])
    (root / rec.NAME).unlink()
    rec.attach(graph, functions, str(root))
    assert graph.observed is None


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ([], "give the test command"),
        (["--", "no-such-command-here"], "cannot run"),
        (["--", sys.executable, "-c", "raise SystemExit(3)"], "exited with 3"),
        (["--", sys.executable, "-c", ""], "ran no project function"),
    ],
)
def test_record_refuses_what_gives_no_recording(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: list[str], message: str
) -> None:
    root = project(tmp_path)
    assert cli.main(["record", str(root), *command]) == 2
    assert message in capsys.readouterr().err
    assert not (root / rec.NAME).exists()


@needs_monitoring
def test_code_that_changes_during_the_run_is_not_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    edits = TESTS + "\n\ndef test_edit():\n    open('app.py', 'a').write('def new(): pass\\n')\n"
    root = project(tmp_path, test_app=edits)
    assert cli.main(["record", str(root), "--", *PYTEST]) == 2
    assert "changed while the tests ran" in capsys.readouterr().err


def test_check_counts_the_recorded_callers(tmp_path: Path) -> None:
    root = project(tmp_path)
    functions, _ = cli.load_project(root)
    (root / ".axiom").mkdir()
    seen = raw((line("target"), [1]), (line("outer"), [1]), pairs=[[1, 0]])

    def count() -> int:
        findings, _, _ = cli.run_check(root, None, 50)
        return next(f.blast_count for f in findings if f.name == "target")

    before = count()
    (root / rec.NAME).write_text(rec.merge([seen], functions, str(root)), encoding="utf-8")
    assert json.loads((root / rec.NAME).read_text())["version"] == rec.VERSION
    assert count() == before + 1
