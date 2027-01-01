# The fact and claim model: typed relations with provenance.
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

KINDS: frozenset[str] = frozenset(
    {
        "defines",
        "calls",
        "refs",
        "imports",
        "decorates",
        "registers",
        "flows",
        "spec",
        "guards",
        "executes",
        "clone_of",
        "changed_in",
        "reads",
        "writes",
        "inherits",
        "uses_type",
        "raises",
        "catches",
        "emits",
        "listens",
        "serves",
        "requests",
        "produces",
        "consumes",
    }
)
TIERS = ("bare", "boosted")

Attr = str | int | float | bool


@dataclass(frozen=True, slots=True)
class Fact:
    """One typed relation `subject -> object`, with the provider that stated it."""

    kind: str
    subject: str
    object: str
    provider: str
    provider_version: str
    tier: str = "bare"
    confidence: str = "exact"
    file: str = ""
    attrs: tuple[tuple[str, Attr], ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown fact kind: {self.kind!r}")
        if self.tier not in TIERS:
            raise ValueError(f"unknown tier: {self.tier!r}")

    def attr(self, name: str, default: Any = None) -> Any:
        """Value of attribute `name`, or `default`."""
        for key, value in self.attrs:
            if key == name:
                return value
        return default

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict (inverse of `from_dict`)."""
        d: dict[str, Any] = {f.name: getattr(self, f.name) for f in fields(self)}
        d["attrs"] = [list(a) for a in self.attrs]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Fact:
        """Rebuild a fact written by `to_dict`."""
        return cls(**{**d, "attrs": tuple((k, v) for k, v in d.get("attrs", ()))})


@dataclass(frozen=True, slots=True)
class Claim:
    """A verdict about a subject, with the facts behind it and what is still missing."""

    kind: str
    subject: str
    verdict: str
    band: str
    evidence: tuple[Fact, ...]
    missing: tuple[str, ...]
