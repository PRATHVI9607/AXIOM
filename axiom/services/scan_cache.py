"""Per-file scan (parse + patch detection) with a content cache and an optional process pool."""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import threading
import time
import zlib
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

from axiom import __version__
from axiom.core.config import get_settings
from axiom.services.ast_service import ParsedFunction
from axiom.services.gc_pause import gc_paused

logger = logging.getLogger(__name__)

SCHEMA = 1
PARALLEL_MIN_FILES = 64
MAX_CACHE_BYTES = 200 * 1024 * 1024
_RULE_MODULES = (
    "axiom.services.ast_service",
    "axiom.services.gnn_service",
    "axiom.services.scope_scan",
    "axiom.services.type_flow",
    "axiom.services.value_flow",
    "axiom.services.flow_models",
    "axiom.services.resolve_cache",
    "axiom.services.taint",
    "axiom.services.sink_models",
    "axiom.services.module_paths",
    "axiom.services.patch_service",
    "axiom.services.credentials",
    "axiom.services.static_select",  # the test-selection facts stored with each file
)
_PATCH_KEYS = ("pattern", "line", "end_line", "description", "verified", "confidence")
# Test/fixture files: credential literals there are fixtures, not secrets.
_TEST_SKIP = frozenset({"hardcoded_credentials"})
Task = tuple[str, bool, bool]  # (path, want_patches, is_test)


@dataclass(frozen=True)
class Candidate:
    """The patch-candidate fields the CLI reports (the heavy edit data is never needed)."""

    pattern: str
    line: int
    end_line: int
    description: str
    verified: bool
    confidence: float


@lru_cache(maxsize=1)
def rules_hash() -> str:
    """Stable hash of every source file that decides what a scan finds."""
    h = hashlib.sha256()
    for name in _RULE_MODULES:
        src = getattr(importlib.import_module(name), "__file__", None)
        h.update(Path(src).read_bytes() if src else name.encode())
    return h.hexdigest()[:16]


# Entry point for workers: module-level, so spawn can import it.
def scan_one(task: Task, facts: bool = False) -> dict[str, Any]:
    """Parse one file and (optionally) detect patches and collect its test-selection facts.

    Returns plain dicts; never raises.
    """
    from axiom.services.ast_service import detect_language, get_parser
    from axiom.services.patch_service import PatchGenerationError, PatchGenerator, decode_source
    from axiom.services.static_select import file_facts

    path, want, test = task
    out: dict[str, Any] = {"functions": [], "patches": [] if want else None, "warn": []}
    try:
        parsed = get_parser().parse_file(path)
        out["functions"] = [f.to_dict() for f in parsed]
        if facts:
            text = Path(path).read_bytes().decode("utf-8", errors="replace")
            out["facts"] = file_facts(path, text, parsed)
    except Exception as exc:  # ParseError or anything else: report it, do not abort the run
        out["warn"].append(f"skipping {path}: {exc}")
    if want:
        try:
            code = decode_source(Path(path).read_bytes())
            cands = PatchGenerator().generate(
                code,
                file_path=path,
                language=detect_language(path) or "python",
                skip=_TEST_SKIP if test else frozenset(),
            )
            out["patches"] = [
                {k: getattr(c, k, 0) for k in _PATCH_KEYS} | {"verified": bool(c.verified)}
                for c in cands
            ]
        except (OSError, ValueError) as exc:
            out["warn"].append(f"patch scan skipped for {path}: {exc}")
        except PatchGenerationError as exc:  # a warning also keeps the result out of the cache
            out["warn"].append(f"patch scan failed for {path}: {exc}")
    return out


def _key(path: str, test: bool) -> str | None:
    try:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None
    # The path is part of the key: function ids are derived from it.
    st = get_settings()
    model = st.llm_patch_model if st.llm_patches else ""
    opts = f"{int(st.llm_patches)}{int(st.property_checks)}{model}"
    raw = f"{digest}\0{path}\0{int(test)}\0{__version__}\0{rules_hash()}"
    if opts != "00":  # default key stays unchanged; AI options get their own entries
        raw += f"\0{opts}"
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _entry_path(cache_dir: Path, key: str) -> Path:
    return cache_dir / key[:2] / key


def _load(cache_dir: Path, key: str, want: bool, facts: bool = False) -> dict[str, Any] | None:
    """A validated entry, or None (missing, corrupt, wrong schema, or lacking what is needed)."""
    p = _entry_path(cache_dir, key)
    try:
        data: dict[str, Any] = json.loads(zlib.decompress(p.read_bytes()))
        if data["schema"] != SCHEMA or (facts and "facts" not in data):
            return None
        data["functions"] = [ParsedFunction.from_dict(d) for d in data["functions"]]
        os.utime(p)  # keep atime fresh for pruning even on noatime mounts
        patches = data["patches"]
        if patches is None:
            return None if want else data
        data["patches"] = [Candidate(**{k: d[k] for k in _PATCH_KEYS}) for d in patches]
        return data
    except (OSError, zlib.error, ValueError, KeyError, TypeError, AttributeError):
        return None


def _store(cache_dir: Path, key: str, res: dict[str, Any]) -> None:
    p = _entry_path(cache_dir, key)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        p.parent.mkdir(mode=0o700, exist_ok=True)
        blob = {"schema": SCHEMA, "functions": res["functions"], "patches": res["patches"]}
        if "facts" in res:
            blob["facts"] = res["facts"]
        tmp.touch(0o600)  # entries hold source text
        tmp.write_bytes(zlib.compress(json.dumps(blob).encode(), 1))
        os.replace(tmp, p)  # atomic: readers never see a partial entry
    except OSError as exc:
        logger.warning("cache write failed: %s", exc)
        tmp.unlink(missing_ok=True)


def prune(cache_dir: Path, limit: int = MAX_CACHE_BYTES) -> int:
    """Delete least-recently-used entries until the cache fits `limit`; returns files removed."""
    files = []
    for p in cache_dir.glob("*/*"):
        try:
            st = p.stat()
        except OSError:
            continue
        files.append((st.st_atime, st.st_size, p))
    total = sum(s for _, s, _ in files)
    removed = 0
    for _, size, p in sorted(files, key=lambda t: t[0]):
        if total <= limit:
            break
        try:
            p.unlink()
        except OSError:
            continue
        total -= size
        removed += 1
    return removed


def _compute(todo: list[Task], jobs: int, facts: bool = False) -> list[dict[str, Any]]:
    one = partial(scan_one, facts=True) if facts else scan_one
    if jobs != 1 and len(todo) > PARALLEL_MIN_FILES:
        try:
            with ProcessPoolExecutor(max_workers=jobs) as ex:
                # chunked map keeps input order (deterministic) and avoids per-file pickling
                return list(ex.map(one, todo, chunksize=max(1, len(todo) // (jobs * 8))))
        except (OSError, BrokenProcessPool, NotImplementedError, RuntimeError) as exc:
            logger.warning("process pool unavailable (%s); scanning serially", exc)
    return [one(t) for t in todo]


@gc_paused()
def scan_files(
    tasks: list[Task],
    jobs: int = 1,
    cache_dir: Path | None = None,
    failed: list[tuple[str, str]] | None = None,
    facts: dict[str, dict[str, Any]] | None = None,
) -> list[tuple[list[ParsedFunction], list[Candidate]]]:
    """Scan each (path, want_patches, is_test) task; results in task order, cached by content.

    Files that could not be (fully) scanned are appended to `failed` as (path, reason).
    `facts`, when given, is filled with each file's test-selection facts.
    """
    keys = [_key(p, t) if cache_dir else None for p, _, t in tasks]
    hits: dict[int, dict[str, Any]] = {}
    for i, k in enumerate(keys):
        if cache_dir and k and (e := _load(cache_dir, k, tasks[i][1], facts is not None)):
            hits[i] = e
    miss = [i for i in range(len(tasks)) if i not in hits]
    t0 = time.perf_counter()
    computed = _compute([tasks[i] for i in miss], jobs, facts is not None)
    out: list[tuple[list[ParsedFunction], list[Candidate]]] = [([], [])] * len(tasks)
    for i, e in hits.items():
        out[i] = (e["functions"], e["patches"] or [])
        if facts is not None:
            facts[tasks[i][0]] = e["facts"]
    for i, res in zip(miss, computed, strict=True):
        for w in res["warn"]:
            logger.warning(w)
        if failed is not None and res["warn"]:  # one entry per file
            failed.append((tasks[i][0], "; ".join(res["warn"])))
        out[i] = (
            [ParsedFunction.from_dict(d) for d in res["functions"]],
            [Candidate(**{k: d[k] for k in _PATCH_KEYS}) for d in res["patches"] or []],
        )
        if facts is not None and "facts" in res:
            facts[tasks[i][0]] = res["facts"]
        if cache_dir and keys[i] and not res["warn"]:
            _store(cache_dir, str(keys[i]), res)
    if cache_dir and miss:
        logger.info(
            "scanned %d files in %.1fs (%d cached)", len(miss), time.perf_counter() - t0, len(hits)
        )
        prune(cache_dir)  # only after writes, and at most once per run
    return out
