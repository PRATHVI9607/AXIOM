# In-memory fact store indexed by kind, subject, object and file.
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from axiom.facts.model import Fact


class FactStore:
    """A deduplicated set of facts, queried by kind, subject, object or file."""

    def __init__(self) -> None:
        self.version = 0
        self.skipped = 0
        self._facts: dict[Fact, None] = {}  # insertion-ordered set
        self._kind: dict[str, list[Fact]] = {}
        self._subject: dict[str, list[Fact]] = {}
        self._object: dict[str, list[Fact]] = {}
        self._file: dict[str, list[Fact]] = {}

    def __len__(self) -> int:
        return len(self._facts)

    def _indexes(self) -> tuple[tuple[dict[str, list[Fact]], str], ...]:
        return (
            (self._kind, "kind"),
            (self._subject, "subject"),
            (self._object, "object"),
            (self._file, "file"),
        )

    def add(self, facts: Iterable[Fact]) -> None:
        """Add facts; ones already present are ignored."""
        known, kinds, subjects = self._facts, self._kind, self._subject
        objects, files = self._object, self._file
        for f in facts:
            if f in known:
                continue
            known[f] = None
            kinds.setdefault(f.kind, []).append(f)
            subjects.setdefault(f.subject, []).append(f)
            objects.setdefault(f.object, []).append(f)
            files.setdefault(f.file, []).append(f)
        self.version += 1

    def replace_file(self, file: str, facts: Iterable[Fact]) -> None:
        """Swap the facts of `file` for `facts`, dropping other files' edges into its functions."""
        own = self._file.get(file, [])
        defined = {f.object for f in own if f.kind == "defines"}
        defined.update(f.subject for f in own if f.kind not in ("defines", "decorates", "imports"))
        dead = set(own)
        for name in defined:
            dead.update(self._object.get(name, ()))
        for f in dead:
            del self._facts[f]
        for index, attr in self._indexes():
            for key in {getattr(f, attr) for f in dead}:
                if kept := [f for f in index[key] if f not in dead]:
                    index[key] = kept
                else:
                    del index[key]
        self.add(facts)

    def by_kind(self, kind: str) -> list[Fact]:
        """Facts of one kind."""
        return list(self._kind.get(kind, ()))

    def outgoing(self, subject: str, kind: str | None = None) -> list[Fact]:
        """Facts whose subject is `subject`, optionally of one kind."""
        return [f for f in self._subject.get(subject, ()) if kind is None or f.kind == kind]

    def incoming(self, object: str, kind: str | None = None) -> list[Fact]:
        """Facts whose object is `object`, optionally of one kind."""
        return [f for f in self._object.get(object, ()) if kind is None or f.kind == kind]

    def files(self) -> set[str]:
        """Every file that states at least one fact."""
        return set(self._file)

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict (inverse of `from_dict`)."""
        return {
            "version": self.version,
            "skipped": self.skipped,
            "facts": [f.to_dict() for f in self._facts],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FactStore:
        """Rebuild a store written by `to_dict`."""
        store = cls()
        store.add(Fact.from_dict(f) for f in d.get("facts", ()))
        store.version = int(d.get("version", 0))
        store.skipped = int(d.get("skipped", 0))
        return store
