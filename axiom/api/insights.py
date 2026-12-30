"""Code-insights API: dead code, cycles, hotspots, modules, clones, test impact (LRU-cached)."""

from __future__ import annotations

import asyncio
import logging
import os
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from fastapi import APIRouter, Depends, HTTPException, Query, status

from axiom.api.deps import get_owned_project, resolve_in_project
from axiom.cli import is_test_path
from axiom.core.safe_open import read_beneath
from axiom.models.api_models import ImpactRequest
from axiom.models.db_models import Project
from axiom.services import insights
from axiom.services.ast_service import MAX_FILE_BYTES, ParsedFunction
from axiom.services.gnn_service import IntentGraph
from axiom.services.insights_view import (
    changed_ids,
    present_clones,
    present_cycles,
    present_dead,
    present_impact,
    present_paths,
    stripper,
)
from axiom.workers.analysis_worker import get_worker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/insights", tags=["insights"])

MAX_IMPORT_FILES = 2000
CACHE_SIZE = 64
_RANK = {"low": 0, "medium": 1, "high": 2}
T = TypeVar("T")
_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()


# ── loading + cache ─────────────────────────────────────────────────────────
async def _load(project: Project) -> tuple[IntentGraph, list[ParsedFunction]]:
    """Graph and parsed functions of a project; 409 when it has not been analyzed yet."""
    worker = get_worker()
    snap = await worker.ensure_snapshot(project.id)
    if snap is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No graph — run analysis first")
    return snap


async def _cached(
    project: Project,
    endpoint: str,
    params: tuple[Any, ...],
    compute: Callable[[IntentGraph, list[ParsedFunction]], T],
) -> T:
    """LRU(64) keyed by (project, graph.version, endpoint, params); computed in an executor."""
    graph, functions = await _load(project)
    key = (project.id, graph.version, endpoint, params)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return cast(T, _CACHE[key])
    result = await asyncio.get_running_loop().run_in_executor(None, compute, graph, functions)
    _CACHE[key] = result
    while len(_CACHE) > CACHE_SIZE:
        _CACHE.popitem(last=False)
    return result


def _unused_imports(project: Project, functions: list[ParsedFunction]) -> list[dict[str, Any]]:
    """Unused imports of up to 2,000 Python files, read only through resolve_in_project."""
    root = Path(project.root_path).resolve()
    out: list[dict[str, Any]] = []
    for fp in sorted({f.file_path for f in functions if f.language == "python"})[:MAX_IMPORT_FILES]:
        try:
            path = resolve_in_project(project, fp)
            rel = os.path.relpath(path, project.root_path)
            raw = read_beneath(project.root_path, rel, MAX_FILE_BYTES)
        except (HTTPException, OSError):
            continue  # moved/unreadable/outside the root: simply not analysed
        rel = path.relative_to(root).as_posix() if Path(fp).is_absolute() else fp
        out.extend(insights.unused_imports(raw.decode("utf-8", errors="replace"), "python", rel))
    return out


# ── routes ──────────────────────────────────────────────────────────────────
@router.get("/{project_id}")
async def get_summary(
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> dict[str, Any]:
    """Headline counts of every insight."""
    root = project.root_path
    return await _cached(
        project,
        "summary",
        (include_guessed,),
        lambda g, f: insights.summary(g, f, root=root, include_guessed=include_guessed),
    )


@router.get("/{project_id}/deadcode")
async def get_deadcode(
    min_confidence: str = Query("low", pattern="^(high|medium|low)$"),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> dict[str, Any]:
    """Dead functions, unused imports and fully dead files (filtered by confidence)."""
    root = project.root_path

    def compute(g: IntentGraph, fns: list[ParsedFunction]) -> dict[str, Any]:
        dead = insights.dead_code(g, fns, root=root, include_guessed=include_guessed)
        return {
            "functions": present_dead(dead, fns),
            "unused_imports": _unused_imports(project, fns),
            "dead_files": insights.dead_files(g, fns, dead, root=root),
        }

    full = await _cached(project, "deadcode", (include_guessed,), compute)
    keep = _RANK[min_confidence]
    return {
        "functions": [d for d in full["functions"] if _RANK[d["confidence"]] >= keep],
        "unused_imports": [u for u in full["unused_imports"] if _RANK[u["confidence"]] >= keep],
        "dead_files": full["dead_files"],
    }


@router.get("/{project_id}/cycles")
async def get_cycles(
    level: str = Query("file", pattern="^(file|function)$"),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Import/call cycles with the shortest example path and where to cut."""
    root = project.root_path
    return await _cached(
        project,
        "cycles",
        (level, include_guessed),
        lambda g, f: present_cycles(
            insights.cycles(g, level=level, include_guessed=include_guessed), level, root
        ),
    )


@router.get("/{project_id}/hotspots")
async def get_hotspots(
    top: int = Query(20, ge=1, le=500),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Most central, most risky functions."""
    root = project.root_path
    return await _cached(
        project,
        "hotspots",
        (top, include_guessed),
        lambda g, f: present_paths(
            insights.hotspots(g, top=top, include_guessed=include_guessed), root, "file_path"
        ),
    )


@router.get("/{project_id}/articulation")
async def get_articulation(
    top: int = Query(50, ge=1, le=500),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Functions whose removal splits the graph."""
    root = project.root_path
    return await _cached(
        project,
        "articulation",
        (top, include_guessed),
        lambda g, f: present_paths(
            insights.articulation_points(g, top=top, include_guessed=include_guessed),
            root,
            "file_path",
        ),
    )


@router.get("/{project_id}/modules")
async def get_modules(project: Project = Depends(get_owned_project)) -> dict[str, Any]:
    """File- and package-level dependency graph with instability."""
    root = project.root_path
    return await _cached(
        project, "modules", (), lambda g, f: insights.modules(g, root=root, functions=f)
    )


@router.get("/{project_id}/clones")
async def get_clones(
    min_tokens: int = Query(40, ge=10, le=5000), project: Project = Depends(get_owned_project)
) -> list[dict[str, Any]]:
    """Duplicate / near-duplicate function groups, members carrying their source."""
    root = project.root_path
    return await _cached(
        project,
        "clones",
        (min_tokens,),
        lambda g, f: present_clones(insights.clones(f, min_tokens=min_tokens), f, root),
    )


@router.post("/{project_id}/impact")
async def post_impact(
    body: ImpactRequest, project: Project = Depends(get_owned_project)
) -> dict[str, Any]:
    """Tests that exercise the changed files/functions (not cached: the input varies)."""
    graph, functions = await _load(project)
    root = project.root_path

    def compute() -> dict[str, Any]:
        ids = changed_ids(functions, set(body.changed_files), set(body.changed_function_ids), root)
        res = insights.test_impact(
            graph, functions, ids, is_test=lambda p: is_test_path(stripper(root)(p))
        )
        res = present_impact(res, root)
        names = {
            f.id: f"{f.function_name} in {stripper(root)(f.file_path)}:{f.start_line}"
            for f in functions
        }
        res["unmapped_names"] = [names.get(u, u) for u in res["unmapped"]]
        return res

    return await asyncio.get_running_loop().run_in_executor(None, compute)
