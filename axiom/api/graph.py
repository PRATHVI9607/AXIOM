"""Intent-graph endpoints (PRD §8.2) — nodes, edges, function detail, and health."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status

from axiom.api.deps import get_owned_project
from axiom.models.api_models import (
    FunctionDetail,
    FunctionRef,
    GraphEdge,
    GraphNode,
    GraphResponse,
    HealthScoreResponse,
)
from axiom.models.db_models import Project
from axiom.services.gnn_service import IntentGraph
from axiom.workers.analysis_worker import get_worker

router = APIRouter(prefix="/graph", tags=["graph"])


async def _graph_or_404(project_id: str) -> IntentGraph:
    graph = await get_worker().ensure_graph(project_id)
    if graph is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No graph — run analysis first")
    return graph


@router.get("/{project_id}", response_model=GraphResponse)
async def get_graph(
    page: int = Query(1, ge=1),
    page_size: int = Query(1000, ge=1, le=2000),
    min_risk: float = Query(0.0, ge=0.0, le=1.0),
    risk_max: float = Query(1.0, ge=0.0, le=1.0),
    q: str = Query("", max_length=200),
    project: Project = Depends(get_owned_project),
) -> GraphResponse:
    """Return one page of the intent graph, riskiest first. Edges only join nodes on the page."""
    graph = await _graph_or_404(project.id)
    needle = q.lower()
    matched = [
        n
        for n in graph.nodes.values()
        if min_risk <= n.risk_score <= risk_max
        and (not needle or needle in n.label.lower() or needle in n.file_path.lower())
    ]
    matched.sort(key=lambda n: (-n.risk_score, n.id))
    start = (page - 1) * page_size
    page_nodes = matched[start : start + page_size]
    ids = {n.id for n in page_nodes}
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
            )
            for n in page_nodes
        ],
        edges=[
            GraphEdge(source=e.source, target=e.target, type=e.type, weight=e.weight)
            for e in graph.edges
            if e.source in ids and e.target in ids
        ],
        total_nodes=len(matched),
        page=page,
        page_size=page_size,
        version=int(getattr(graph, "version", 0)),
        truncated=start + page_size < len(matched),
    )


@router.get("/{project_id}/health", response_model=HealthScoreResponse)
async def graph_health(project: Project = Depends(get_owned_project)) -> HealthScoreResponse:
    """Codebase health and risk buckets. Trends stay 0.0 — no score history is kept yet."""
    graph = await _graph_or_404(project.id)
    scores = [n.risk_score for n in graph.nodes.values()]
    return HealthScoreResponse(
        current_score=get_worker().gnn.codebase_health(graph),
        high_risk_count=sum(s >= 0.6 for s in scores),
        medium_risk_count=sum(0.3 <= s < 0.6 for s in scores),
        low_risk_count=sum(s < 0.3 for s in scores),
    )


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

    calls = [e for e in graph.edges if e.type.upper() == "CALLS"]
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
        callers=callers,
        callees=callees,
    )
