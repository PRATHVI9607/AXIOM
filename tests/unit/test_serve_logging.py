"""`axiom serve` logs at AXIOM_LOG_LEVEL, in-process and in the reload worker."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

# uvicorn.run is replaced by what each mode does: import the app here, or in a fresh process.
SCRIPT = """
import subprocess, sys, uvicorn
from axiom import cli
from axiom.core import security

PROBE = "import axiom.main, logging; print('level', logging.getLogger('axiom.x').getEffectiveLevel())"

def run(app, **kwargs):
    if kwargs["reload"]:
        subprocess.run([sys.executable, "-c", PROBE], check=True)
    else:
        exec(PROBE)

uvicorn.run = run
security.validate_startup = lambda *a: None
cli.run_migrations = lambda: None
sys.exit(cli.main(["serve", *sys.argv[1:]]))
"""


@pytest.mark.parametrize("flags", [[], ["--reload"]], ids=["in-process", "reload"])
def test_serve_applies_the_configured_log_level(tmp_path: Path, flags: list[str]) -> None:
    env = {**os.environ, "AXIOM_LOG_LEVEL": "debug", "PYTHONPATH": os.pathsep.join(sys.path)}
    done = subprocess.run(
        [sys.executable, "-c", SCRIPT, *flags],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "level 10" in done.stdout, done.stdout + done.stderr
