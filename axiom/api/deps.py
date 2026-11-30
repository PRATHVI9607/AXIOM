"""Shared route dependencies: project ownership and project-confined file resolution."""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.core.database import get_db
from axiom.core.security import CurrentUser, get_current_user, require_role
from axiom.models.db_models import Project
from axiom.services.ast_service import EXT_TO_LANG

__all__ = ["get_owned_project", "resolve_in_project", "require_role", "validate_root_path"]


async def get_owned_project(
    project_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Project:
    """Return the project if `user` may access it; 404 otherwise (never leaks existence)."""
    project = await db.get(Project, project_id)
    if project is None or (user.key_project_id and user.key_project_id != project.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    if not user.is_admin and project.owner_id != user.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


def resolve_in_project(project: Project, file_path: str, must_exist: bool = True) -> Path:
    """Resolve `file_path` (relative to the root, or absolute) inside the project root.

    400 if it escapes the root (incl. via symlinks) or is not a supported source file.
    """
    root = Path(project.root_path).resolve()
    candidate = Path(file_path).expanduser()
    resolved = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Path is outside the project root")
    if resolved.suffix.lower() not in EXT_TO_LANG:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unsupported source file type")
    if must_exist and not resolved.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found in project")
    return resolved


def validate_root_path(root_path: str, allowed_roots: list[Path]) -> str:
    """Return the resolved project root; 400 if not an absolute existing directory."""
    raw = Path(root_path).expanduser()
    if not raw.is_absolute():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path must be absolute")
    root = raw.resolve()
    if not root.is_dir():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path is not an existing directory")
    if root == Path(root.anchor):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path cannot be the filesystem root")
    if allowed_roots and not any(root.is_relative_to(a) for a in allowed_roots):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path is outside the allowed roots")
    return str(root)
