"""Intent-graph endpoints (PRD §8.2) — nodes, edges, function detail, and health."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project, list_query, stamp_graph_version
from axiom.core.database import get_db
from axiom.core.security import CurrentUser, get_current_user
from axiom.models.api_models import (
    FileFindingPage,
    FunctionDetail,
    FunctionPage,
    FunctionRef,
    GraphEdge,
    GraphNode,
    GraphResponse,
    HealthPoint,
    HealthScoreResponse,
    OverviewFunction,
    OverviewResponse,
    RuntimeFunction,
    RuntimeResponse,
    SimilarFunction,
    SimilarResponse,
    TracerStatus,
)
from axiom.models.db_models import HealthHistory, Project
from axiom.services import gnn_service, graph_store, insight_cache
from axiom.services.ebpf_service import get_tracer
from axiom.services.gnn_service import GraphNode as Function
from axiom.services.gnn_service import IntentGraph, Use, prod_nodes
from axiom.services.graph_view import (
    file_findings,
    matching,
    neighbourhood,
    risk_order,
    signals_of,
)
from axiom.services.paging import ListQuery, paginate
from axiom.workers.analysis_worker import get_worker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/graph", tags=["graph"], dependencies=[Depends(stamp_graph_version)])

MAX_HISTORY_POINTS = 120
T = TypeVar("T")


async def _offload(compute: Callable[[], T]) -> T:
    """Graph walks are CPU work: run them off the event loop."""
    return await asyncio.get_running_loop().run_in_executor(None, compute)


def _node(n: Function) -> GraphNode:
    return GraphNode(
        id=n.id,
        label=n.label,
        risk_score=n.risk_score,
        language=n.language,
        file_path=n.file_path,
        start_line=n.start_line,
        end_line=n.end_line,
        signals=signals_of(n),
        test=bool((n.features or {}).get("test")),
    )


def _edges(graph: IntentGraph, ids: set[str], wanted: set[str]) -> list[GraphEdge]:
    """Edges of the wanted types that join two of `ids`."""
    return [
        GraphEdge(
            source=e.source,
            target=e.target,
            type=e.type,
            weight=e.weight,
            confidence=e.confidence,
        )
        for e in graph.edges_for(Use.VIEW)
        if e.type.upper() in wanted and e.source in ids and e.target in ids
    ]


def _edge_types(
    edge_types: str = Query("CALLS,REF", max_length=200, description="Comma-separated edge types"),
) -> set[str]:
    """The requested edge types, upper-cased; an unknown one is a 422."""
    wanted = {t.strip().upper() for t in edge_types.split(",") if t.strip()}
    if unknown := sorted(wanted - set(gnn_service.EDGE_TYPES)):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Unknown edge types: {', '.join(unknown)}. Known: {', '.join(gnn_service.EDGE_TYPES)}",
        )
    return wanted


def _utc(dt: datetime) -> datetime:
    """Treat naive DB datetimes (SQLite) as UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def downsample(rows: list[HealthHistory], limit: int = MAX_HISTORY_POINTS) -> list[HealthHistory]:
    """Evenly thin ``rows`` to at most ``limit`` points, always keeping the last (and first)."""
    n = len(rows)
    if n <= limit:
        return rows
    if limit < 2:
        return rows[n - max(limit, 0) :]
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
    project: Project = Depends(get_owned_project),
    wanted: set[str] = Depends(_edge_types),
) -> GraphResponse:
    """Return one page of the intent graph, riskiest first. Edges only join nodes on the page."""
    graph = await _graph_or_404(project.id)

    def compute() -> GraphResponse:
        matched = matching(
            graph, q=q, min_risk=min_risk, risk_max=risk_max, include_tests=include_tests
        )
        matched.sort(key=lambda n: (-n.risk_score, n.id))
        start = (page - 1) * page_size
        page_nodes = matched[start : start + page_size]
        return GraphResponse(
            nodes=[_node(n) for n in page_nodes],
            edges=_edges(graph, {n.id for n in page_nodes}, wanted),
            total_nodes=len(matched),
            page=page,
            page_size=page_size,
            version=int(getattr(graph, "version", 0)),
            truncated=start + page_size < len(matched),
        )

    return await _offload(compute)


@router.get("/{project_id}/functions", response_model=FunctionPage)
async def list_functions(
    listing: ListQuery = Depends(list_query),
    sort: str = Query("risk", pattern="^(risk|name|file|size)$"),
    min_risk: float = Query(0.0, ge=0.0, le=1.0),
    include_tests: bool = Query(False),
    project: Project = Depends(get_owned_project),
) -> FunctionPage:
    """Functions without edges: searched, sorted and paged (100 rows unless `limit` says so)."""
    graph = await _graph_or_404(project.id)
    limit = listing.limit or 100

    def compute() -> FunctionPage:
        rows = sorted(
            matching(graph, q=listing.q, min_risk=min_risk, include_tests=include_tests),
            key=risk_order,
        )
        if sort == "risk" and listing.order == "asc":
            rows.reverse()
        page_rows, total = paginate(
            rows,
            listing.model_copy(update={"sort": sort, "limit": limit, "q": ""}),
            text=lambda n: n.label,
            keys={
                "name": lambda n: n.label.lower(),
                "file": lambda n: n.file_path,
                "size": lambda n: n.end_line - n.start_line,
            },
        )
        return FunctionPage(
            items=[_node(n) for n in page_rows], total=total, limit=limit, offset=listing.offset
        )

    return await _offload(compute)


@router.get("/{project_id}/files", response_model=FileFindingPage)
async def list_files(
    listing: ListQuery = Depends(list_query),
    sort: str = Query("risk", pattern="^(risk|path|functions)$"),
    flagged: bool = Query(False, description="Only files with a matched risk signal"),
    project: Project = Depends(get_owned_project),
) -> FileFindingPage:
    """Security findings per file: searched, sorted and paged (50 rows unless `limit` says so)."""
    graph = await _graph_or_404(project.id)
    limit = listing.limit or 50

    def compute() -> FileFindingPage:
        rows = [r for r in file_findings(graph) if r["signals"] or not flagged]
        page_rows, total = paginate(
            rows,
            listing.model_copy(update={"sort": sort, "limit": limit}),
            text=lambda r: r["file_path"],
            keys={
                "risk": lambda r: r["risk_score"],
                "path": lambda r: r["file_path"],
                "functions": lambda r: r["functions"],
            },
        )
        return FileFindingPage.model_validate(
            {"items": page_rows, "total": total, "limit": limit, "offset": listing.offset}
        )

    return await _offload(compute)


@router.get("/{project_id}/subgraph", response_model=GraphResponse)
async def get_subgraph(
    focus: list[str] = Query(default=[], max_length=50, description="Expanded functions"),
    include: list[str] = Query(default=[], max_length=100, description="Extra nodes to show"),
    seeds: int = Query(40, ge=0, le=200, description="Riskiest matching functions to start from"),
    limit: int = Query(150, ge=1, le=500),
    min_risk: float = Query(0.0, ge=0.0, le=1.0),
    q: str = Query("", max_length=200),
    include_tests: bool = Query(False),
    project: Project = Depends(get_owned_project),
    wanted: set[str] = Depends(_edge_types),
) -> GraphResponse:
    """The riskiest matching functions plus their neighbourhoods, never the whole graph."""
    graph = await _graph_or_404(project.id)

    def compute() -> GraphResponse:
        matched = sorted(
            matching(graph, q=q, min_risk=min_risk, include_tests=include_tests), key=risk_order
        )
        nodes = neighbourhood(
            graph, matched[:seeds], focus=focus, include=include, wanted=wanted, limit=limit
        )
        return GraphResponse(
            nodes=[_node(n) for n in nodes],
            edges=_edges(graph, {n.id for n in nodes}, wanted),
            total_nodes=len(matched),
            page=1,
            page_size=limit,
            version=int(getattr(graph, "version", 0)),
            truncated=len(nodes) < len(matched),
        )

    return await _offload(compute)


@router.get("/{project_id}/health", response_model=HealthScoreResponse)
async def graph_health(
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db, scope="function"),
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


@router.get("/{project_id}/overview", response_model=OverviewResponse)
async def overview(
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OverviewResponse:
    """Everything the dashboard's first screen needs, in one request.

    `insights` is null until the background computation has finished.
    """
    health = await graph_health(project, db)
    worker = get_worker()
    snapshot = await worker.ensure_snapshot(project.id)
    if snapshot is None:  # dropped between the two reads
        raise HTTPException(status.HTTP_409_CONFLICT, "Project has not been analyzed yet")
    graph, functions = snapshot
    cache = insight_cache.of(graph, functions, project.root_path)
    cache.warm(lambda: worker.get_graph(project.id) is graph)

    def compute() -> tuple[list[OverviewFunction], int]:
        rows = sorted(matching(graph), key=risk_order)
        top = [
            OverviewFunction(
                **_node(n).model_dump(),
                loc=_count(n.features.get("loc")),
                branches=_count(n.features.get("branches")),
            )
            for n in rows[:5]
        ]
        return top, len(rows)

    top, total = await _offload(compute)
    return OverviewResponse(
        health=health, top=top, total=total, insights=cache.peek("summary", False)
    )


def _is_number(value: Any) -> bool:
    """True for a finite number that fits a float. Features also come from the tracer and stored
    snapshots, and JSON integers have no upper bound."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _count(value: Any) -> int | None:
    """`value` as an integer; None unless it is a finite number."""
    return int(value) if _is_number(value) else None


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
            syscall_count=_count(n.features["syscall_count"]) or 0,
            categories={k: int(v) for k, v in _float_map(n.features.get("syscall_hist")).items()},
            file_access_count=_count(n.features.get("file_access_count")) or 0,
            net_connect_count=_count(n.features.get("net_connect_count")) or 0,
            spawn_count=_count(n.features.get("spawn_count")) or 0,
            priv_esc_count=_count(n.features.get("priv_esc_count")) or 0,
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
    return {str(k): float(v) for k, v in raw.items() if _is_number(v)}


def _str_map(raw: Any) -> dict[str, str]:
    """String view of a feature dict ({} when absent or not a dict)."""
    return {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}


@router.get("/{project_id}/function/{function_id:path}/similar", response_model=SimilarResponse)
async def similar_functions(
    function_id: str,
    k: int = Query(5, ge=1, le=20),
    project: Project = Depends(get_owned_project),
) -> SimilarResponse:
    """Functions closest in embedding space to this one (same project, itself excluded).
    Empty when the vector store has no embedding for it."""
    graph = await _graph_or_404(project.id)
    if function_id not in graph.nodes:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown function")
    store = get_worker().store
    try:
        hits, semantic = await asyncio.get_running_loop().run_in_executor(
            None, store.similar, project.id, function_id, 2 * k + 1
        )
    except Exception as exc:  # noqa: BLE001 - an unavailable store is an empty answer
        logger.warning("Similar-function lookup failed: %s", exc)
        return SimilarResponse(semantic=False, results=[])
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
    return SimilarResponse(semantic=semantic, results=out[:k])


@router.get("/{project_id}/function/{function_id:path}", response_model=FunctionDetail)
async def function_detail(
    function_id: str,
    refs_limit: int | None = Query(None, ge=1, le=2000, description="Cap callers and callees"),
    project: Project = Depends(get_owned_project),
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

    def neighbours() -> tuple[list[FunctionRef], list[FunctionRef]]:
        calls = graph.call_edges(Use.BLAST, include_guessed=False)
        return (
            [r for e in calls if e.target == function_id and (r := ref(e.source))],
            [r for e in calls if e.source == function_id and (r := ref(e.target))],
        )

    callers, callees = await _offload(neighbours)
    # `signals` keeps its dict shape (dashboard compat); names/metrics are additive.
    scalars = {k: v for k, v in node.features.items() if isinstance(v, (int, float, str, bool))}
    raw = node.features.get("signals")
    names = [str(x) for x in raw] if isinstance(raw, (list, tuple)) else []
    metrics = {k: float(v) for k, v in scalars.items() if _is_number(v)}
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
        callers=callers[:refs_limit],
        callees=callees[:refs_limit],
        caller_total=len(callers),
        callee_total=len(callees),
    )
