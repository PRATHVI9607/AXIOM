# Checks that a version tag publishes to every release channel.
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"


def test_tag_publishes_to_every_channel() -> None:
    """PyPI trusted publishing is bound to the file name release.yml, so it must not be renamed."""
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert {"release", "docker", "pypi", "marketplace", "openvsx"} <= set(jobs)
    for name in ("pypi", "marketplace", "openvsx"):  # docker builds from the tag on its own
        assert "release" in jobs[name]["needs"]


def test_open_vsx_fails_without_a_token() -> None:
    """A missing OVSX_PAT must fail the job, never skip publishing silently."""
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["openvsx"]["steps"]
    script = next(s["run"] for s in steps if "ovsx" in s.get("run", ""))
    assert 'if [ -z "$OVSX_PAT" ]' in script and "exit 1" in script
