"""Optional boosted JS/TS call resolution by the TypeScript compiler, run as a node subprocess.

Off unless `AXIOM_TYPESCRIPT` names a `typescript` package directory, or is `project` to use the
analysed project's own (which runs that project's code: only for trusted repositories). Results
are cached per file, valid while the file and everything it imports are unchanged."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from axiom.core.config import get_settings

logger = logging.getLogger(__name__)

SCRIPT = Path(__file__).with_name("ts_resolve.js")
SOURCES = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")
TIMEOUT = 300
_CACHE = "ts_calls.json"

# (line of the call, called name, target file, first and last line of the target function)
Call = tuple[int, str, str, int, int]


def package(root: str) -> Path | None:
    """The configured `typescript` package directory; None when the tier is off or missing."""
    setting = get_settings().typescript.strip()
    if not setting or not shutil.which("node"):
        return None
    if setting == "project":
        folders = (Path(root), *Path(root).parents)
        found = next((d / "node_modules" / "typescript" for d in folders if _has_ts(d)), None)
    else:
        found = Path(setting).expanduser()
    if found is None or not (found / "package.json").is_file():
        logger.warning("typescript not found (AXIOM_TYPESCRIPT=%s): base JS/TS tier only", setting)
        return None
    return found.resolve()


def version(ts: Path) -> str:
    """Version of the `typescript` package at `ts` ('' when unreadable)."""
    try:
        return str(json.loads((ts / "package.json").read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _has_ts(folder: Path) -> bool:
    return (folder / "node_modules" / "typescript" / "package.json").is_file()


def _digest(path: str) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _run(ts: Path, root: str, files: list[str], query: list[str]) -> dict[str, Any] | None:
    payload = {"typescript": str(ts), "root": root, "files": files, "query": query}
    try:
        done = subprocess.run(
            ["node", "--max-old-space-size=2048", str(SCRIPT)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=True,
            cwd=SCRIPT.parent,
        )
        out = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        tail = getattr(exc, "stderr", "") or ""
        logger.warning("typescript resolution failed, base tier only: %s %s", exc, tail[-500:])
        return None
    return out if isinstance(out, dict) else None


def resolve_calls(
    files: list[str], ts: Path, cache_dir: Path | None = None
) -> dict[str, list[Call]]:
    """Calls of each of `files` (absolute paths) whose declaration is in one of them.

    Blocking: call from a worker thread or process, never the event loop."""
    files = sorted(f for f in set(files) if f.endswith(SOURCES))
    if not files:
        return {}
    root = os.path.commonpath([os.path.dirname(f) for f in files])
    hashes = {f: _digest(f) for f in files}
    # a file added or removed, a new compiler or a new script can change any resolution
    version = (ts / "package.json").read_bytes() + SCRIPT.read_bytes()
    key = hashlib.sha256(version + "\0".join(files).encode()).hexdigest()
    entries: dict[str, Any] = {}
    cache = cache_dir / _CACHE if cache_dir else None
    if cache and cache.is_file():
        try:
            stored = json.loads(cache.read_text(encoding="utf-8"))
            entries = stored["files"] if stored["key"] == key else {}
        except (OSError, ValueError, KeyError, TypeError):
            entries = {}
    fresh = {
        f: e for f, e in entries.items() if all(hashes.get(d) == h for d, h in e["deps"].items())
    }
    stale = [f for f in files if f not in fresh]
    if stale:
        out = _run(ts, root, files, stale)
        if out is None:
            return {}
        imports = {f: e["imports"] for f, e in (fresh | out).items()}
        for f, entry in out.items():
            seen, todo = {f}, [f]
            while todo:  # transitive: a re-export changes what an importer's call means
                for dep in imports.get(todo.pop(), []):
                    if dep not in seen:
                        seen.add(dep)
                        todo.append(dep)
            entry["deps"] = {d: hashes.get(d, "") for d in seen}
            fresh[f] = entry
        if cache:
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps({"key": key, "files": fresh}), encoding="utf-8")
            except OSError as exc:
                logger.warning("typescript cache not written: %s", exc)
    return {f: [tuple(c) for c in e["calls"]] for f, e in fresh.items()}
