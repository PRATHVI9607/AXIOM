# Checks that a version tag publishes to every release channel.
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"


def test_tag_publishes_to_every_channel() -> None:
    """PyPI trusted publishing is bound to the file name release.yml, so it must not be renamed."""
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert {"release", "docker", "pypi", "marketplace"} <= set(jobs)
    for name in ("pypi", "marketplace"):  # docker builds from the tag on its own
        assert "release" in jobs[name]["needs"]
