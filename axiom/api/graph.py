"""Intent-graph endpoints (PRD §8.2) — nodes, edges, function detail, and health."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project
from axiom.core.database import get_db
from axiom.core.security import CurrentUser, get_current_user
from axiom.models.api_models import (
    FunctionDetail,
    FunctionRef,
    GraphEdge,
    GraphNode,
    GraphResponse,
    HealthPoint,
    HealthScoreResponse,
    RuntimeFunction,
    RuntimeResponse,
    SimilarFunction,
    TracerStatus,
)
from axiom.models.db_models import HealthHistory, Project
from axiom.services import graph_store
from axiom.services.ebpf_service import get_tracer
from axiom.services.gnn_service import IntentGraph, prod_nodes
from axiom.workers.analysis_worker import get_worker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/graph", tags=["graph"])

MAX_HISTORY_POINTS = 120


def _utc(dt: datetime) -> datetime:
    """Treat naive DB datetimes (SQLite) as UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def downsample(rows: list[HealthHistory], limit: int = MAX_HISTORY_POINTS) -> list[HealthHistory]:
    """Evenly thin ``rows`` to at most ``limit`` points, always keeping the first and last."""
    n = len(rows)
    if n <= limit:
        return rows
    return [rows[round(i * (n - 1) / (limit - 1))] for i in range(limit)]


async def _graph_or_404(project_id: str) -> IntentGraph:
    graph = await get_worker().ensure_graph(project_id)
    if graph is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Project has not been analyzed yet")
    return graph


@router.get("/{project_id}", response_model=GraphResponse)
async def get_graph(
    page: int = Query(1, ge=1),
    page_size: int = Query(1000, ge=1, le=2000),
    min_risk: float = Query(0.0, ge=0.0, le=1.0),
    risk_max: float = Query(1.0, ge=0.0, le=1.0),
    q: str = Query("", max_length=200),
    include_tests: bool = Query(False, description="Also list test/fixture functions"),
    edge_types: str = Query("CALLS,REF", max_length=200, description="Comma-separated edge types"),
    project: Project = Depends(get_owned_project),
) -> GraphResponse:
    """Return one page of the intent graph, riskiest first. Edges only join nodes on the page."""
    graph = await _graph_or_404(project.id)
    needle = q.lower()
    matched = [
        n
        for n in prod_nodes(graph, include_tests)
        if min_risk <= n.risk_score <= risk_max
        and (not needle or needle in n.label.lower() or needle in n.file_path.lower())
    ]
    matched.sort(key=lambda n: (-n.risk_score, n.id))
    start = (page - 1) * page_size
    page_nodes = matched[start : start + page_size]
    ids = {n.id for n in page_nodes}
    wanted = {t.strip().upper() for t in edge_types.split(",") if t.strip()}
    return GraphResponse(
        nodes=[
            GraphNode(
                id=n.id,
                label=n.label,
                risk_score=n.risk_score,
                language=n.language,
                file_path=n.file_path,
                start_line=n.start_line,
                end_line=n.end_line,
                signals=[str(x) for x in (n.features or {}).get("signals", [])],
                test=bool((n.features or {}).get("test")),
            )
            for n in page_nodes
        ],
        edges=[
            GraphEdge(
                source=e.source,
                target=e.target,
                type=e.type,
                weight=e.weight,
                confidence=e.confidence,
            )
            for e in graph.edges
            if e.type.upper() in wanted and e.source in ids and e.target in ids
        ],
        total_nodes=len(matched),
        page=page,
        page_size=page_size,
        version=int(getattr(graph, "version", 0)),
        truncated=start + page_size < len(matched),
    )


@router.get("/{project_id}/health", response_model=HealthScoreResponse)
async def graph_health(
    project: Project = Depends(get_owned_project), db: AsyncSession = Depends(get_db)
) -> HealthScoreResponse:
    """Codebase health, risk buckets, 7/30-day score deltas and the last 30 days of history."""
    graph = await _graph_or_404(project.id)
    current = get_worker().gnn.codebase_health(graph)
    high, medium, low = graph_store.risk_bands(n.risk_score for n in prod_nodes(graph))
    now = datetime.now(UTC)
    cut30 = now - timedelta(days=30)
    cut7 = now - timedelta(days=7)
    rows = list(
        (
            await db.execute(
                select(HealthHistory)
                .where(HealthHistory.project_id == project.id, HealthHistory.created_at > cut30)
                .order_by(HealthHistory.created_at, HealthHistory.id)
            )
        ).scalars()
    )

    async def trend(cut: datetime) -> float:
        """Current minus the latest score at/before ``cut``, else the oldest in-window score."""
        before = (
            await db.execute(
                select(HealthHistory.score)
                .where(HealthHistory.project_id == project.id, HealthHistory.created_at <= cut)
                .order_by(HealthHistory.created_at.desc(), HealthHistory.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if before is None:
            inside = [r for r in rows if _utc(r.created_at) > cut]
            if not inside:
                return 0.0
            before = inside[0].score
        return round(current - before, 4)

    return HealthScoreResponse(
        current_score=current,
        trend_7d=await trend(cut7),
        trend_30d=await trend(cut30),
        high_risk_count=high,
        medium_risk_count=medium,
        low_risk_count=low,
        history=[
            HealthPoint(version=r.version, score=r.score, created_at=_utc(r.created_at))
            for r in downsample(rows)
        ],
    )


@router.get("/{project_id}/runtime", response_model=RuntimeResponse)
async def runtime_info(
    function_id: str | None = Query(None, min_length=1, max_length=2000),
    project: Project = Depends(get_owned_project),
    user: CurrentUser = Depends(get_current_user),
) -> RuntimeResponse:
    """Tracer status and the runtime features the last analysis attached to functions.

    Not being analyzed yet is an empty list, so the status is always readable. Opened paths
    come from host processes matched by name only, so they are returned to admins only.
    """
    tracer = get_tracer()
    status_ = TracerStatus(enabled=tracer.enabled, connected=await tracer.is_available())
    graph = await get_worker().ensure_graph(project.id)
    nodes = list(graph.nodes.values()) if graph is not None else []
    if function_id is not None:
        nodes = [n for n in nodes if n.id == function_id]
        if not nodes:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown function")
    functions = [
        RuntimeFunction(
            function_id=n.id,
            label=n.label,
            file_path=n.file_path,
            syscall_count=int(n.features["syscall_count"]),
            categories={k: int(v) for k, v in _float_map(n.features.get("syscall_hist")).items()},
            file_access_count=int(n.features.get("file_access_count", 0)),
            net_connect_count=int(n.features.get("net_connect_count", 0)),
            spawn_count=int(n.features.get("spawn_count", 0)),
            priv_esc_count=int(n.features.get("priv_esc_count", 0)),
            top_paths=[str(p) for p in n.features.get("top_paths") or []] if user.is_admin else [],
        )
        for n in nodes
        if "syscall_count" in n.features
    ]
    functions.sort(key=lambda f: (-f.syscall_count, f.function_id))
    return RuntimeResponse(tracer=status_, functions=functions)


def _float_map(raw: Any) -> dict[str, float]:
    """Numeric entries of a feature dict ({} when absent or not a dict)."""
    if not isinstance(raw, dict):
        return {}
    return {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float))}


def _str_map(raw: Any) -> dict[str, str]:
    """String view of a feature dict ({} when absent or not a dict)."""
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


@router.get(
    "/{project_id}/function/{function_id:path}/similar", response_model=list[SimilarFunction]
)
async def similar_functions(
    function_id: str,
    k: int = Query(5, ge=1, le=20),
    project: Project = Depends(get_owned_project),
) -> list[SimilarFunction]:
    """Functions closest in embedding space to this one (same project, itself excluded).
    Empty when the vector store has no embedding for it."""
    graph = await _graph_or_404(project.id)
    if function_id not in graph.nodes:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown function")
    store = get_worker().store
    try:
        hits = await asyncio.get_running_loop().run_in_executor(
            None, store.similar, project.id, function_id, 2 * k + 1
        )
    except Exception as exc:  # noqa: BLE001 - an unavailable store is an empty answer
        logger.warning("Similar-function lookup failed: %s", exc)
        return []
    out: list[SimilarFunction] = []
    for h in hits:
        node = graph.nodes.get(h["function_id"])
        if node is None or node.id == function_id:
            continue
        out.append(
            SimilarFunction(
                function_id=node.id,
                label=node.label,
                file_path=node.file_path,
                start_line=node.start_line,
                similarity=round(1.0 - float(h["distance"]), 4),
                risk_score=node.risk_score,
            )
        )
    return out[:k]


@router.get("/{project_id}/function/{function_id:path}", response_model=FunctionDetail)
async def function_detail(
    function_id: str, project: Project = Depends(get_owned_project)
) -> FunctionDetail:
    """One function's location, risk, signals, and direct callers/callees."""
    graph = await _graph_or_404(project.id)
    node = graph.nodes.get(function_id)
    if node is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown function")

    def ref(node_id: str) -> FunctionRef | None:
        other = graph.nodes.get(node_id)
        if other is None:
            return None
        return FunctionRef(
            id=other.id, label=other.label, file_path=other.file_path, risk_score=other.risk_score
        )

    calls = graph.call_edges(include_guessed=False)
    callers = [r for e in calls if e.target == function_id and (r := ref(e.source))]
    callees = [r for e in calls if e.source == function_id and (r := ref(e.target))]
    # `signals` keeps its dict shape (dashboard compat); names/metrics are additive.
    scalars = {k: v for k, v in node.features.items() if isinstance(v, (int, float, str, bool))}
    raw = node.features.get("signals")
    names = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else []
    metrics = {
        k: float(v)
        for k, v in scalars.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    signals: dict[str, Any] = scalars
    return FunctionDetail(
        id=node.id,
        label=node.label,
        language=node.language,
        file_path=node.file_path,
        start_line=node.start_line,
        end_line=node.end_line,
        risk_score=node.risk_score,
        signals=signals,
        signal_names=names,
        metrics=metrics,
        risk_breakdown=_float_map(node.features.get("risk_breakdown")),
        taint=_str_map(node.features.get("taint")),
        gnn_risk=(
            float(g) if isinstance(g := node.features.get("gnn_risk"), (int, float)) else None
        ),
        callers=callers,
        callees=callees,
    )
