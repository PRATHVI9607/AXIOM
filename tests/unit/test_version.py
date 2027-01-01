# Every declared version matches axiom.__version__.
import json
import re
import tomllib
from pathlib import Path

import pytest

from axiom import __version__

ROOT = Path(__file__).resolve().parents[2]


def _json(path: str) -> list[str]:
    data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    locked = data.get("packages", {}).get("", {})
    return [data["version"], *([locked["version"]] if locked else [])]


def _find(path: str, pattern: str) -> list[str]:
    return re.findall(pattern, (ROOT / path).read_text(encoding="utf-8"), re.MULTILINE)


SEMVER = r"(\d+\.\d+\.\d+)"
DECLARED = {
    "pyproject.toml": lambda p: [tomllib.loads((ROOT / p).read_text())["project"]["version"]],
    "dashboard/package.json": _json,
    "dashboard/package-lock.json": _json,
    "vscode-extension/package.json": _json,
    "vscode-extension/package-lock.json": _json,
    "k8s/helm/axiom/Chart.yaml": lambda p: _find(p, rf'^(?:appV|v)ersion: "?{SEMVER}'),
    "k8s/helm/axiom/values.yaml": lambda p: _find(p, rf'^  tag: "{SEMVER}"'),
    "PRODUCTION.md": lambda p: _find(p, rf"image\.tag={SEMVER}"),
    "docs/DEMO.md": lambda p: _find(p, rf"(?:guide \(v|axiom:|# AXIOM ){SEMVER}"),
    "CHANGELOG.md": lambda p: _find(p, rf"^## {SEMVER}")[:1],
}


@pytest.mark.parametrize("path", DECLARED)
def test_declared_version_matches(path: str) -> None:
    found = DECLARED[path](path)
    assert found and set(found) == {__version__}
