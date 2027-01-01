# In-memory fact store indexed by kind, subject, object and file.
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from axiom.facts.model import Fact

# A short bucket is a list (removal scans at most this many); a longer one becomes an
# insertion-ordered dict. Dicts for every key would double the store's memory.
_SHORT = 32
Index = dict[str, "list[Fact] | dict[Fact, None]"]


class FactStore:
    """A deduplicated set of facts, queried by kind, subject, object or file."""

    def __init__(self) -> None:
        self.version = 0
        self.skipped = 0
        self._count = 0
        # the file index holds every fact once and is what deduplicates them
        self._file: dict[str, dict[Fact, None]] = {}
        self._kind: Index = {}
        self._subject: Index = {}
        self._object: Index = {}

    def __len__(self) -> int:
        return self._count

    def _indexes(self) -> tuple[tuple[Index, str], ...]:
        return ((self._kind, "kind"), (self._subject, "subject"), (self._object, "object"))

    def add(self, facts: Iterable[Fact]) -> None:
        """Add facts; ones already present are ignored."""
        files, indexes = self._file, self._indexes()
        for f in facts:
            own = files.get(f.file)
            if own is None:
                own = files[f.file] = {}
            elif f in own:
                continue
            own[f] = None
            self._count += 1
            for index, attr in indexes:
                key = getattr(f, attr)
                bucket = index.get(key)
                if bucket is None:
                    index[key] = [f]
                elif isinstance(bucket, dict):
                    bucket[f] = None
                else:
                    bucket.append(f)
                    if len(bucket) > _SHORT:
                        index[key] = dict.fromkeys(bucket)
        self.version += 1

    def replace_file(self, file: str, facts: Iterable[Fact]) -> None:
        """Swap the facts of `file` for `facts`, dropping other files' edges into its functions."""
        own = self._file.get(file, {})
        defined = {f.object for f in own if f.kind == "defines"}
        defined.update(f.subject for f in own if f.kind not in ("defines", "decorates", "imports"))
        dead = dict.fromkeys(own)
        for name in defined:
            dead.update(dict.fromkeys(self._object.get(name, ())))
        indexes = self._indexes()
        for f in dead:
            self._count -= 1
            stated = self._file[f.file]
            del stated[f]
            if not stated:
                del self._file[f.file]
            for index, attr in indexes:
                key = getattr(f, attr)
                bucket = index[key]
                if isinstance(bucket, dict):
                    del bucket[f]
                else:
                    bucket.remove(f)
                if not bucket:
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
            "facts": [f.to_dict() for own in self._file.values() for f in own],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any], versions: Mapping[str, str]) -> FactStore:
        """Rebuild a store written by `to_dict`.

        `versions` maps each provider name to its current version. A fact stated by any
        other version raises `ValueError`: the caller has to rebuild the store.
        """
        store = cls()
        facts = [Fact.from_dict(f) for f in d.get("facts", ())]
        for f in facts:
            if versions.get(f.provider) != f.provider_version:
                raise ValueError(f"stale {f.provider!r} facts: version {f.provider_version}")
        store.add(facts)
        store.version = int(d.get("version", 0))
        store.skipped = int(d.get("skipped", 0))
        return store
