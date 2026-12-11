"""Patch endpoints (PRD §8.3) — generate, list, accept, reject patches."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project, resolve_in_project
from axiom.core.database import get_db
from axiom.models.api_models import PatchGenerateRequest, PatchOut
from axiom.models.db_models import Patch, Project
from axiom.services.ast_service import EXT_TO_LANG
from axiom.services.patch_service import get_patch_generator

router = APIRouter(prefix="/patches", tags=["patches"])


def _to_out(patch: Patch) -> PatchOut:
    return PatchOut(
        patch_id=patch.id,
        function_id=patch.function_id,
        pattern=patch.pattern,
        confidence=patch.confidence,
        original=patch.original_code,
        patched=patch.patched_code,
        verified=patch.verified,
        test_results=patch.test_results or {},
        line=patch.line,
        diff=patch.diff,
        description=patch.description,
        file_path=patch.file_path,
        status=patch.status,
        source=patch.source,
        created_at=patch.created_at,
    )


async def _owned_patch(db: AsyncSession, project_id: str, patch_id: str) -> Patch:
    result = await db.execute(
        select(Patch).where(Patch.id == patch_id, Patch.project_id == project_id)
    )
    patch = result.scalar_one_or_none()
    if patch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patch not found")
    return patch


@router.post("/{project_id}/generate", response_model=list[PatchOut])
async def generate_patches(
    body: PatchGenerateRequest,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db),
) -> list[PatchOut]:
    """Detect risk patterns in a project file and persist verified patch candidates."""
    path = resolve_in_project(project, body.file_path)
    loop = asyncio.get_running_loop()
    try:
        code = await loop.run_in_executor(
            None, lambda: path.read_text(encoding="utf-8", errors="replace")
        )
    except OSError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot read file") from exc
    language = EXT_TO_LANG.get(path.suffix.lower(), "python")
    generator = get_patch_generator()
    candidates = await loop.run_in_executor(
        None, lambda: generator.generate(code, file_path=str(path), language=language)
    )
    out: list[PatchOut] = []
    for c in candidates:
        patch = Patch(
            project_id=project.id,
            pattern=c.pattern,
            original_code=c.original,
            patched_code=c.patched,
            confidence=c.confidence,
            verified=c.verified,
            test_results=c.test_results,
            file_path=str(path),
            line=getattr(c, "line", None),
            diff=getattr(c, "diff", None),
            description=getattr(c, "description", None),
            source=getattr(c, "source", "template"),
        )
        db.add(patch)
        await db.flush()
        await db.refresh(patch)
        out.append(_to_out(patch))
    return out


@router.get("/{project_id}", response_model=list[PatchOut])
async def list_patches(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db),
) -> list[PatchOut]:
    """List a project's patches, newest first."""
    result = await db.execute(
        select(Patch)
        .where(Patch.project_id == project.id)
        .order_by(Patch.created_at.desc(), Patch.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return [_to_out(p) for p in result.scalars().all()]


@router.get("/{project_id}/{patch_id}", response_model=PatchOut)
async def get_patch(
    patch_id: str,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db),
) -> PatchOut:
    """Fetch one patch (404 if it does not belong to this project)."""
    return _to_out(await _owned_patch(db, project.id, patch_id))


async def _set_status(db: AsyncSession, project: Project, patch_id: str, new: str) -> PatchOut:
    patch = await _owned_patch(db, project.id, patch_id)
    patch.status = new
    await db.flush()
    return _to_out(patch)


@router.post("/{project_id}/{patch_id}/accept", response_model=PatchOut)
async def accept_patch(
    patch_id: str,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db),
) -> PatchOut:
    """Mark a patch accepted."""
    return await _set_status(db, project, patch_id, "accepted")


@router.post("/{project_id}/{patch_id}/reject", response_model=PatchOut)
async def reject_patch(
    patch_id: str,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db),
) -> PatchOut:
    """Mark a patch rejected."""
    return await _set_status(db, project, patch_id, "rejected")
