# Fact model: validation, hashing and dict round trip.
from __future__ import annotations

import pytest

from axiom.facts.model import KINDS, Fact


def _fact(**kw: object) -> Fact:
    base: dict[str, object] = dict(
        kind="calls", subject="a", object="b", provider="p", provider_version="1",
        attrs=(("line", 12), ("weight", 0.5)),
    )  # fmt: skip
    return Fact(**(base | kw))  # type: ignore[arg-type]


def test_kinds_are_the_specified_set() -> None:
    assert {
        "defines", "calls", "refs", "imports", "decorates", "registers",
        "flows", "spec", "guards", "executes", "clone_of", "changed_in",
        "reads", "writes", "inherits", "uses_type", "raises", "catches",
        "emits", "listens", "serves", "requests", "produces", "consumes",
    } == KINDS  # fmt: skip


def test_fact_round_trips() -> None:
    f = _fact(tier="boosted", confidence="guess", file="x y.py")
    assert Fact.from_dict(f.to_dict()) == f


def test_unknown_kind_rejected() -> None:
    with pytest.raises(ValueError):
        _fact(kind="bogus")


def test_unknown_tier_rejected() -> None:
    with pytest.raises(ValueError):
        _fact(tier="gold")


def test_fact_is_hashable() -> None:
    assert len({_fact(), _fact()}) == 1


def test_attr_lookup() -> None:
    f = _fact()
    assert f.attr("line") == 12
    assert f.attr("x", 0) == 0
