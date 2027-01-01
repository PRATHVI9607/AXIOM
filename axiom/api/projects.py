"""Project CRUD endpoints (PRD §8.4) — every route is owner-scoped."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import (
    ensure_root_unclaimed,
    get_owned_project,
    get_owned_project_row,
    validate_root_path,
)
from axiom.core.config import Settings, get_settings
from axiom.core.database import get_db
from axiom.core.security import CurrentUser, get_current_user
from axiom.models.api_models import ProjectCreateRequest, ProjectOut
from axiom.models.db_models import Project
from axiom.workers.analysis_worker import get_worker

router = APIRouter(prefix="/projects", tags=["projects"])


@router.post("", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreateRequest,
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(get_settings),
) -> ProjectOut:
    """Create a project owned by the caller. Root must be an existing absolute directory.

    With auth on, 409 if the root overlaps a project of another user.
    """
    if current.key_project_id:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Project-scoped API keys cannot create projects"
        )
    root_path = await asyncio.get_running_loop().run_in_executor(
        None,
        lambda: validate_root_path(body.root_path, settings.allowed_roots_for(current.user_id)),
    )
    project = Project(
        name=body.name,
        root_path=root_path,
        languages=body.languages,
        owner_id=current.user_id,
    )
    db.add(project)
    await db.flush()
    if settings.auth_required:
        await ensure_root_unclaimed(db, project.root_path, current.user_id)
    return ProjectOut.model_validate(project)


@router.get("", response_model=list[ProjectOut])
async def list_projects(
    all: bool = False,  # noqa: A002 - public query param name
    current: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> list[ProjectOut]:
    """List the caller's projects; `?all=true` (admin only) lists every project."""
    query = select(Project).order_by(Project.created_at)
    if all:
        if not current.is_admin:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Requires role 'admin'")
    else:
        query = query.where(Project.owner_id == current.user_id)
    if current.key_project_id:
        query = query.where(Project.id == current.key_project_id)
    result = await db.execute(query)
    return [ProjectOut.model_validate(p) for p in result.scalars().all()]


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project: Project = Depends(get_owned_project)) -> ProjectOut:
    """Return one project (404 if unknown or not yours)."""
    return ProjectOut.model_validate(project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project: Project = Depends(get_owned_project_row),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Delete a project; the DB cascades patches/jobs/snapshots/keys, then caches are evicted."""
    project_id = project.id
    await db.execute(delete(Project).where(Project.id == project_id))
    await db.commit()
    await get_worker().drop_project(project_id)
