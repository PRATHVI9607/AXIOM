"""`axiom break`: run the tests on a copy of the project, healthy and with one function broken.

The difference is the proven part of the blast radius. A failure ends its test, which hides every
caller that would have come later, so the broken run is repeated: each round lets the function work
until a caller needs it that no earlier round has tried.

The copy keeps the project's files safe, edits and test output included. It is not a security
sandbox: tests still reach the network, databases and absolute paths, as they do when run by hand.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from axiom.core.config import Settings

ROUNDS = 12
MIN_TIMEOUT = 60.0  # seconds for one broken run; a slow suite gets ten times its healthy run
MAX_SECONDS = 30 * 60  # for `in_child`: nobody is there to press Ctrl-C
NOT_COPIED = shutil.ignore_patterns(
    ".git", ".venv", "venv", ".tox", ".nox", "node_modules", "__pycache__", ".axiom", ".*_cache"
)


@dataclass
class Outcome:
    """What happened when the function failed. Names are "<path>:<first line>"."""

    tests: list[str] = field(default_factory=list)  # that run the function
    failed: list[str] = field(default_factory=list)  # of those, newly failing
    broke: set[str] = field(default_factory=set)
    tried: set[str] = field(default_factory=set)
    rounds: int = 0
    finished: bool = False  # every caller on the stack had its turn
    hung: bool = False


def copy_project(root: Path, into: Path) -> Path:
    """A copy of the project without environments and caches; its links stay inside the copy."""
    copy = into / root.name
    shutil.copytree(root, copy, symlinks=True, ignore=NOT_COPIED)
    for folder, dirs, files in os.walk(copy):
        for name in [*dirs, *files]:
            link = Path(folder, name)
            if not link.is_symlink():
                continue
            # where the link led before the copy: the same relative link may lead elsewhere now
            goal = Path(os.path.realpath(root / link.relative_to(copy)))
            link.unlink()
            if goal.is_relative_to(root):
                link.symlink_to(copy / goal.relative_to(root))
            elif goal.is_dir():
                shutil.copytree(goal, link, ignore=NOT_COPIED, ignore_dangling_symlinks=True)
            elif goal.is_file():
                shutil.copy2(goal, link)
    return copy


def _command(command: Sequence[str], root: Path, copy: Path) -> list[str]:
    """The command for the copy: the same program, with paths into the project moved."""
    program = command[0]
    if os.sep in program and not os.path.isabs(program):
        program = str(root / program)  # `.venv/bin/pytest`: environments are not copied
    prefix = str(root) + os.sep
    moved = [str(copy / a.removeprefix(prefix)) if a.startswith(prefix) else a for a in command[1:]]
    return [program, *moved]


def _run(
    command: list[str], root: Path, copy: Path, work: Path, plan: dict[str, Any], limit: float
) -> dict[str, set[str]] | None:
    """One pytest run with the plugin, or None if it took longer than `limit` seconds."""
    for old in work.glob("out.*"):
        old.unlink()
    (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    plugins = str(Path(__file__).resolve().parents[1] / "recorder")
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [plugins, os.environ.get("PYTHONPATH")])),
        "PYTEST_ADDOPTS": f"-p axiom_break {os.environ.get('PYTEST_ADDOPTS', '')}".strip(),
        "PYTHONDONTWRITEBYTECODE": "1",
        "AXIOM_CALLS_ROOT": str(copy),
        "AXIOM_BREAK_ORIGINAL": str(root),
        "AXIOM_BREAK_PLAN": str(work / "plan.json"),
        "AXIOM_BREAK_OUT": str(work / "out"),
    }
    with (work / "log").open("w+b") as log:
        try:
            process = subprocess.Popen(
                command, cwd=copy, env=env, stdin=subprocess.DEVNULL, stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True,
            )  # fmt: skip
        except OSError as exc:
            raise RuntimeError(f"cannot run {command[0]}: {exc.strerror}") from exc
        try:
            code = process.wait(limit or None)
        except subprocess.TimeoutExpired:
            return None
        finally:
            try:  # also what the tests started and left behind
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            process.wait()
        log.seek(0)
        said = log.read()[-1500:].decode("utf-8", "replace")
    found = [json.loads(p.read_text("utf-8")) for p in work.glob("out.*")]
    if code not in (0, 1) or not found:
        raise RuntimeError(f"the test command exited with {code}:\n{said}")
    return {key: {x for one in found for x in one[key]} for key in found[0]}


def run(
    root: Path, pristine: Path, command: Sequence[str], target: str, say: Callable[[str], None]
) -> Outcome:
    """Run the tests healthy, then with `target` broken. RuntimeError if they cannot tell.

    Every run gets a new copy of `pristine`: tests may write to their project.
    """
    root, pristine = root.resolve(), pristine.resolve()
    with tempfile.TemporaryDirectory(prefix="axiom-break-") as tmp:
        runs = Path(tmp).resolve() / "runs"
        here = _command(command, root, runs / pristine.name)

        def once(plan: dict[str, Any], limit: float) -> dict[str, set[str]] | None:
            shutil.rmtree(runs, ignore_errors=True)
            runs.mkdir()
            return _run(here, root, copy_project(pristine, runs), Path(tmp), plan, limit)

        plan: dict[str, Any] = {"target": target, "break": False, "tests": [], "tried": []}
        say("healthy run")
        start = time.monotonic()
        healthy = once(plan, 0)
        assert healthy is not None  # no limit, so it ended
        limit = max(MIN_TIMEOUT, 10 * (time.monotonic() - start))
        if healthy["strayed"]:
            raise RuntimeError(
                f"the tests import the original project, not the copy: {min(healthy['strayed'])}"
            )
        out = Outcome(tests=sorted(healthy["hits"]))
        if not out.tests:
            raise RuntimeError("no test runs this function: nothing can be proven about it")
        failed: set[str] = set()
        while out.rounds < ROUNDS and not out.finished:
            out.rounds += 1
            say(f"broken run {out.rounds} ({len(out.tests)} tests)")
            plan = {"target": target, "break": True, "tests": out.tests, "tried": sorted(out.tried)}
            got = once(plan, limit)
            if got is None and out.rounds == 1:
                raise RuntimeError(
                    f"with it broken, the tests did not end in {limit:.0f} s: nothing was seen. "
                    "Give fewer tests, for example: -- pytest tests/test_one.py"
                )
            if got is None:
                out.hung = True
                break
            failed |= got["failed"] - healthy["failed"]
            out.broke |= got["broke"]
            out.finished = got["tried"] <= out.tried
            out.tried |= got["tried"]
        out.failed = sorted(failed)
    return out


def _child_env() -> dict[str, str]:
    """The environment without the server's own settings: tests must not find its database."""
    own = {str(f.alias).upper() for f in Settings.model_fields.values()}
    return {
        k: v for k, v in os.environ.items() if k.upper() not in own or k.upper().startswith("XDG_")
    }


async def in_child(
    root: str, function_id: str, command: Sequence[str], progress: Callable[[str], Awaitable[None]]
) -> dict[str, Any]:
    """The JSON of `axiom break`, run as a child process. RuntimeError with its message if it fails.

    Cancelling stops the child, which stops its tests and removes its copies.
    """
    child = await asyncio.create_subprocess_exec(
        *(sys.executable, "-m", "axiom.cli", "break", function_id, root, "--format", "json"),
        *("--", *command),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_child_env(),
    )  # fmt: skip
    assert child.stdout is not None and child.stderr is not None
    said: list[str] = []

    async def listen(stream: asyncio.StreamReader) -> None:
        async for raw in stream:
            line = raw.decode("utf-8", "replace").rstrip()
            if line.startswith("axiom break: "):
                await progress(line.removeprefix("axiom break: "))
            else:
                said.append(line)

    reading = asyncio.gather(child.stdout.read(), listen(child.stderr))
    try:
        async with asyncio.timeout(MAX_SECONDS):
            out, _ = await reading
            code = await child.wait()
    except TimeoutError as exc:
        raise RuntimeError(
            f"stopped after {MAX_SECONDS // 60} minutes: choose fewer tests in AXIOM_TEST_COMMAND"
        ) from exc
    finally:
        if child.returncode is None:
            child.terminate()
            await child.wait()
    if code != 0:
        raise RuntimeError("\n".join(said[-30:]).removeprefix("error: ") or f"exited with {code}")
    result: dict[str, Any] = json.loads(out)
    return result
