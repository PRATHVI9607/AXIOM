"""Analysis endpoints (PRD §8.1) — trigger and retrieve code intelligence."""

from __future__ import annotations

import asyncio
import logging
import shlex
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project, resolve_in_project
from axiom.core.config import Settings
from axiom.core.database import AsyncSessionLocal, get_db
from axiom.core.security import CurrentUser, app_settings, get_current_user
from axiom.models.api_models import (
    AnalyzeFileRequest,
    AnalyzeFunctionRequest,
    AnalyzeSaveRequest,
    AnalyzeSaveResponse,
    BlastRadiusEntry,
    BreakRequest,
    FunctionAnalysis,
    JobResponse,
    JobStatus,
)
from axiom.models.db_models import AnalysisJob
from axiom.services import break_run
from axiom.services.graph_store import GraphLoadError
from axiom.workers.analysis_worker import get_worker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/analyze", tags=["analysis"])


def _now() -> datetime:
    return datetime.now(UTC)


async def _run_job(job_id: str, project_id: str, paths: list[str], root: str, full: bool) -> None:
    """Background task: run analysis and record queued -> running -> done/failed."""
    logger.info("job %s started (%d files, full=%s)", job_id, len(paths), full)
    async with AsyncSessionLocal() as db:
        job = await db.get(AnalysisJob, job_id)
        if job is None:  # project deleted before the task ran
            logger.warning("job %s vanished before start", job_id)
            return
        job.status, job.started_at = "running", _now()
        await db.commit()
        failed: list[str] = []
        try:
            graph, functions = await get_worker().analyze_paths(
                project_id, paths, root=root, full=full, job_id=job_id, failed=failed
            )
            job.status = "done"
            job.result = {
                "functions": len(functions),
                "files": len(paths),
                "nodes": len(graph.nodes),
            }
            if failed:  # "done", but not the whole truth without these
                job.result["failed_files"] = failed
        except Exception as exc:  # noqa: BLE001 - background boundary: record, never crash the loop
            logger.exception("job %s failed", job_id)
            job.status, job.error = "failed", f"{type(exc).__name__}: {exc}"[:2000]
        job.completed_at = _now()
        try:
            await db.commit()
        except Exception:  # noqa: BLE001 - project may have been deleted mid-run
            logger.warning("job %s: could not persist final state", job_id)
            await db.rollback()
    logger.info("job %s finished: %s", job_id, job.status)


async def _enqueue(
    db: AsyncSession,
    background: BackgroundTasks,
    project_id: str,
    root: str,
    paths: list[str],
    full: bool,
    job_type: str,
    target: str | None,
) -> str:
    job_id = uuid.uuid4().hex
    db.add(AnalysisJob(id=job_id, project_id=project_id, type=job_type, target=target))
    await db.commit()  # the background task reads this row from its own session
    background.add_task(_run_job, job_id, project_id, paths, root, full)
    return job_id


@router.post("/file", response_model=JobResponse)
async def analyze_file(
    body: AnalyzeFileRequest,
    background: BackgroundTasks,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> JobResponse:
    """Incrementally (re)analyze one file inside the project root."""
    project = await get_owned_project(body.project_id, current, db, settings)
    path = str(resolve_in_project(project, body.file_path, must_exist=False))
    job_id = await _enqueue(
        db, background, project.id, project.root_path, [path], False, "file", path
    )
    return JobResponse(job_id=job_id, status="queued", estimated_seconds=2)


@router.post("/save", response_model=AnalyzeSaveResponse)
async def analyze_save(
    body: AnalyzeSaveRequest,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> AnalyzeSaveResponse:
    """Re-analyze a saved file and answer with its diagnostics (503 if the state is unreadable)."""
    project = await get_owned_project(body.project_id, current, db, settings)
    path = str(resolve_in_project(project, body.file_path, must_exist=False))
    await db.close()  # the analysis does not need the request's connection
    try:
        out, graph_version = await get_worker().analyze_save(project.id, path, project.root_path)
    except GraphLoadError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
    return AnalyzeSaveResponse(version=body.version, graph_version=graph_version, **out)


@router.post("/workspace", response_model=JobResponse)
async def analyze_workspace(
    project_id: str,
    background: BackgroundTasks,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> JobResponse:
    """Full workspace scan for a project (honors the project's languages)."""
    project = await get_owned_project(project_id, current, db, settings)
    worker = get_worker()
    loop = asyncio.get_running_loop()
    files = await loop.run_in_executor(
        None, worker.collect_source_files, project.root_path, project.languages or None
    )
    if not files:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No source files found in project root")
    job_id = await _enqueue(
        db, background, project.id, project.root_path, files, True, "full", project.root_path
    )
    return JobResponse(job_id=job_id, status="queued", estimated_seconds=max(5, len(files) // 10))


_breaking: asyncio.Task[None] | None = None  # one at a time: each runs a whole test suite


async def _run_break(job_id: str, root: str, function_id: str, command: list[str]) -> None:
    """Run `axiom break` for a job; its progress, then its result, end up in the job row."""
    async with AsyncSessionLocal() as db:
        job = await db.get(AnalysisJob, job_id)
        if job is None:  # project deleted before the task ran
            return

        running = job

        async def progress(text: str) -> None:
            running.result = {"progress": text}
            await db.commit()

        job.status, job.started_at = "running", _now()
        try:
            await progress("starting")
            job.result = await break_run.in_child(root, function_id, command, progress)
            job.status = "done"
        except (asyncio.CancelledError, Exception) as exc:  # noqa: BLE001 - record, never crash
            stopped = isinstance(exc, asyncio.CancelledError)
            if not stopped and not isinstance(exc, RuntimeError):
                logger.exception("break job %s failed", job_id)
            await db.rollback()
            job = await db.get(AnalysisJob, job_id)
            if job is None:  # project deleted while it ran
                return
            said = "the server stopped" if stopped else str(exc) or type(exc).__name__
            job.status, job.error = "failed", said[:2000]
        job.completed_at = _now()
        await db.commit()


async def stop_break() -> None:
    """Stop a running break job, its tests included (server shutdown)."""
    if _breaking is not None and not _breaking.done():
        _breaking.cancel()
        await asyncio.wait([_breaking])


@router.post("/break", response_model=JobResponse)
async def break_function(
    body: BreakRequest,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> JobResponse:
    """Make a function fail in a copy of the project and see which callers fail with it.

    This runs the project's tests, so it is only for the single local user (403 with auth on) and
    only with the command the server was started with (409 without AXIOM_TEST_COMMAND). 404 for an
    unknown function, 422 if it is not Python, 409 while another one runs. Poll the job for the
    result.
    """
    global _breaking
    project = await get_owned_project(body.project_id, current, db, settings)
    if settings.auth_required:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Running tests is only possible on a local server"
        )
    try:
        command = shlex.split(settings.test_command)
    except ValueError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"AXIOM_TEST_COMMAND is not a command: {exc}"
        ) from exc
    if not command:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This runs your tests, so it is off until you say how: start the server with "
            'AXIOM_TEST_COMMAND, for example AXIOM_TEST_COMMAND=".venv/bin/pytest"',
        )
    snapshot = await get_worker().ensure_snapshot(project.id)
    if snapshot is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "No analysis yet — run /analyze/workspace first"
        )
    target = next((f for f in snapshot[1] if f.id == body.function_id), None)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown function")
    if target.language != "python":
        raise HTTPException(422, "Only Python functions can be broken")
    if _breaking is not None and not _breaking.done():
        raise HTTPException(status.HTTP_409_CONFLICT, "Another function is being broken: wait")
    job_id, name = uuid.uuid4().hex, target.qualified_name
    # taken before the next await: a second request must see it
    saved = asyncio.Event()

    async def start() -> None:
        await saved.wait()
        await _run_break(job_id, project.root_path, target.id, command)

    _breaking = asyncio.create_task(start())
    try:
        db.add(AnalysisJob(id=job_id, project_id=project.id, type="break", target=name))
        await db.commit()  # the task reads this row from its own session
    except BaseException:
        _breaking.cancel()
        raise
    saved.set()
    return JobResponse(job_id=job_id, status="queued", estimated_seconds=60)


@router.get("/jobs/{job_id}", response_model=JobStatus)
async def get_job(
    job_id: str,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> JobStatus:
    """Poll an analysis job (404 if unknown or not yours)."""
    job = await db.get(AnalysisJob, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    await get_owned_project(job.project_id, current, db, settings)
    return JobStatus(
        job_id=job.id,
        project_id=job.project_id,
        type=job.type,
        status=job.status,
        error=job.error,
        result=job.result,
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
    )


@router.post("/function", response_model=FunctionAnalysis)
async def analyze_function(
    body: AnalyzeFunctionRequest,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> FunctionAnalysis:
    """Blast radius for a function: 404 unknown function/project, 409 no graph yet."""
    project = await get_owned_project(body.project_id, current, db, settings)
    worker = get_worker()
    if await worker.ensure_graph(project.id) is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "No analysis yet — run /analyze/workspace first"
        )
    try:
        result = await worker.analyze_function(
            project.id,
            body.function_id,
            include_guessed=body.include_guessed,
            root=project.root_path,
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown function") from exc
    return FunctionAnalysis(
        function_id=result["function_id"],
        function_name=result["function_name"],
        risk_score=result["risk_score"],
        blast_radius=[BlastRadiusEntry(**b) for b in result["blast_radius"]],
        analysis_time_ms=result["analysis_time_ms"],
    )
