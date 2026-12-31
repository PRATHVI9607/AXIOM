"""Slot bookkeeping of the shared insight results under failure and eviction."""

import threading
from concurrent.futures import Future
from typing import Any

import pytest

from axiom.services import insight_cache, insights
from axiom.services.gnn_service import IntentGraph


def _blocked(monkeypatch: pytest.MonkeyPatch, outcome: Exception | None) -> tuple[Any, ...]:
    """A cache with `modules()` running on a thread until released."""
    running, release = threading.Event(), threading.Event()

    def modules(*args: Any, **kwargs: Any) -> dict[str, Any]:
        running.set()
        assert release.wait(5)
        if outcome:
            raise outcome
        return {}

    monkeypatch.setattr(insights, "modules", modules)
    cache = insight_cache.GraphInsights(IntentGraph(), [], ".")

    def call() -> None:
        try:
            cache.modules()
        except RuntimeError:
            pass

    thread = threading.Thread(target=call)
    thread.start()
    assert running.wait(5)
    return cache, release, thread


def test_an_older_failure_leaves_a_newer_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    cache, release, thread = _blocked(monkeypatch, RuntimeError("boom"))
    newer: Future[Any] = Future()
    cache._slots[("modules",)] = newer
    release.set()
    thread.join()
    assert cache._slots.get(("modules",)) is newer


def test_eviction_skips_computations_still_running(monkeypatch: pytest.MonkeyPatch) -> None:
    cache, release, thread = _blocked(monkeypatch, None)
    monkeypatch.setattr(insights, "clones", lambda *a, **k: [])
    for min_tokens in range(insight_cache.MAX_ENTRIES + 3):
        cache.clone_groups(min_tokens)
    assert ("modules",) in cache._slots
    assert len(cache._slots) == insight_cache.MAX_ENTRIES
    release.set()
    thread.join()
