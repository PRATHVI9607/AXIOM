# An old configuration that still sets a removed feature's variable must load, with a warning.
"""AXIOM_GNN_WEIGHTS: ignored, warned about once, from the environment or .env."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from axiom.core import config


@pytest.fixture(autouse=True)
def fresh_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AXIOM_GNN_WEIGHTS", raising=False)
    config.environment_settings.cache_clear()
    yield
    config.environment_settings.cache_clear()


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    with caplog.at_level(logging.WARNING, logger="axiom.core.config"):
        config.get_settings()
        config.get_settings()
    return [r.getMessage() for r in caplog.records if "AXIOM_GNN_WEIGHTS" in r.getMessage()]


@pytest.mark.parametrize("source", ["environment", "dotenv"])
def test_removed_gnn_setting_loads_with_one_warning(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    if source == "environment":
        monkeypatch.setenv("AXIOM_GNN_WEIGHTS", "/old/model.pt")
    else:
        (tmp_path / ".env").write_text("AXIOM_GNN_WEIGHTS=/old/model.pt\n")
    messages = _warnings(caplog)
    assert len(messages) == 1 and "ignored" in messages[0]
    assert not hasattr(config.get_settings(), "gnn_weights")


def test_no_warning_without_it(caplog: pytest.LogCaptureFixture) -> None:
    assert _warnings(caplog) == []
