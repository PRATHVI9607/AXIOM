"""Natural-language code search endpoint over an analyzed project's functions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status

from axiom.api.deps import get_owned_project, stamp_graph_version
from axiom.models.api_models import SearchHit, SearchResponse
from axiom.models.db_models import Project
from axiom.services.search import search_functions
from axiom.workers.analysis_worker import get_worker

router = APIRouter(prefix="/search", tags=["search"], dependencies=[Depends(stamp_graph_version)])


@router.get("/{project_id}", response_model=SearchResponse)
async def search_code(
    q: str = Query(..., min_length=1, max_length=500, pattern=r"\S"),
    k: int = Query(10, ge=1, le=50),
    project: Project = Depends(get_owned_project),
) -> SearchResponse:
    """Functions matching a plain-language description, best first.

    ``semantic=false`` means the embedding provider is unavailable or disabled and the ranking is
    by shared words only. ``indexed < total`` means a re-analysis is needed to cover the rest.
    With a remote embedding provider the query text (never source) is sent to it.
    """
    worker = get_worker()
    snapshot = await worker.ensure_snapshot(project.id)
    if snapshot is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Project has not been analyzed yet")
    graph, functions = snapshot
    result = await search_functions(
        worker.embedder,
        worker.store,
        project.id,
        [f for f in functions if f.id in graph.nodes],
        q.strip(),
        k,
    )
    return SearchResponse(
        semantic=result.semantic,
        hint=result.hint,
        indexed=result.indexed,
        total=result.total,
        results=[
            SearchHit(
                function_id=fn.id,
                label=graph.nodes[fn.id].label,
                file_path=graph.nodes[fn.id].file_path,
                start_line=graph.nodes[fn.id].start_line,
                score=round(score, 4),
                risk_score=graph.nodes[fn.id].risk_score,
            )
            for fn, score in result.hits
        ],
    )
