"""Shared route dependencies: project ownership and project-confined file resolution."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from pathlib import Path

from fastapi import Depends, HTTPException, Query, Response, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.cli import GitRepo, find_repository
from axiom.core.config import Settings
from axiom.core.database import get_db, is_postgres
from axiom.core.security import CurrentUser, app_settings, get_current_user
from axiom.models.db_models import Project
from axiom.services import graph_store
from axiom.services.ast_service import EXT_TO_LANG
from axiom.services.paging import ListQuery

__all__ = [
    "confine_repository",
    "ensure_root_unclaimed",
    "get_owned_project",
    "get_owned_project_row",
    "resolve_in_project",
    "validate_root_path",
]

_ROOTS_LOCK_NS = 0x41584D  # advisory-lock namespace of project-root registration


def list_query(
    limit: int | None = Query(None, ge=1, le=1000),
    offset: int = Query(0, ge=0, le=10_000_000),
    q: str = Query("", max_length=200),
    order: str = Query("", pattern="^(asc|desc)?$"),
) -> ListQuery:
    """Shared list parameters; each route validates its own `sort`."""
    return ListQuery(limit=limit, offset=offset, q=q, order=order)


def _within(root: Path, allowed_roots: list[Path] | None) -> bool:
    """True if the resolved `root` lies under an allowed root (None = unrestricted)."""
    return allowed_roots is None or any(root.is_relative_to(a) for a in allowed_roots)


def _root_still_allowed(project: Project, settings: Settings) -> bool:
    """The owner's current roots, not the ones in force when the project was registered."""
    allowed = settings.allowed_roots_for(project.owner_id)
    return _within(Path(project.root_path).resolve(), allowed)


async def get_owned_project_row(
    project_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> Project:
    """The project row if `user` owns it; 404 otherwise (never leaks existence).

    Does not check the root, so only for operations that read no files (deleting).
    """
    project = await db.get(Project, project_id)
    if project is None or (user.key_project_id and user.key_project_id != project.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    if not user.is_admin and project.owner_id != user.user_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Project not found")
    return project


async def get_owned_project(
    project_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db, scope="function"),
    settings: Settings = Depends(app_settings),
) -> Project:
    """The project if `user` owns it and its root is still allowed; else 404 or 403."""
    project = await get_owned_project_row(project_id, user, db)
    loop = asyncio.get_running_loop()
    if not await loop.run_in_executor(None, _root_still_allowed, project, settings):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Project root is outside your allowed roots")
    return project


async def stamp_graph_version(
    response: Response, project: Project = Depends(get_owned_project)
) -> None:
    """Router dependency: `X-Graph-Version`, the analysis version a reply is at least as new as.

    Read before the handler reads the graph, so it can understate that version but never overstate.
    """
    version = await graph_store.db_version(project.id)
    response.headers["X-Graph-Version"] = str(version or 0)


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


def validate_root_path(root_path: str, allowed_roots: list[Path] | None) -> str:
    """Return the resolved project root; 400 if not an absolute existing directory."""
    raw = Path(root_path).expanduser()
    if not raw.is_absolute():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path must be absolute")
    root = raw.resolve()
    if not root.is_dir():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path is not an existing directory")
    if root == Path(root.anchor):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path cannot be the filesystem root")
    if not _within(root, allowed_roots):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "root_path is outside the allowed roots")
    return str(root)


def _case_insensitive(path: Path) -> bool:
    """True if the filesystem holding `path` ignores case (probed on its nearest cased name)."""
    for p in (path, *path.parents):
        if p.name != p.name.swapcase() and p.exists():
            try:
                return os.path.samefile(p, p.with_name(p.name.swapcase()))
            except OSError:  # the other spelling does not exist: case matters
                return False
    return False


def _overlaps_any(root_path: str, others: Sequence[str]) -> bool:
    """True if `root_path` equals, is inside or contains any of `others` (symlinks resolved)."""
    root = Path(root_path)
    for other in (Path(p).resolve() for p in others):
        a, b = root, other
        if _case_insensitive(a) or _case_insensitive(b):
            a, b = Path(str(a).casefold()), Path(str(b).casefold())
        if a.is_relative_to(b) or b.is_relative_to(a):
            return True
    return False


async def ensure_root_unclaimed(db: AsyncSession, root_path: str, user_id: str) -> None:
    """409 if `root_path` equals, is inside or contains another owner's project root.

    Call after flushing the new row: on SQLite that write lock serializes concurrent creates;
    Postgres takes a transaction advisory lock. Both are held until commit or rollback.
    """
    if is_postgres():
        # two-key form: its own keyspace, so it cannot collide with project_lock's hashtext(id)
        await db.execute(text("SELECT pg_advisory_xact_lock(:ns, 0)"), {"ns": _ROOTS_LOCK_NS})
    others = await db.scalars(
        select(Project.root_path).where(Project.owner_id.is_distinct_from(user_id))
    )
    loop = asyncio.get_running_loop()
    if await loop.run_in_executor(None, _overlaps_any, root_path, others.all()):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "root_path overlaps a project registered by another user"
        )


def _borrows_objects(objects: Path) -> bool:
    """True if a git object store reads anything outside itself: a symlink or an alternate."""

    def fail(exc: OSError) -> None:
        raise exc  # unlistable directories could still be traversed by git

    if objects.is_symlink():
        return True
    try:
        for dirpath, dirs, files in os.walk(objects, onerror=fail, followlinks=False):
            if any(os.path.islink(os.path.join(dirpath, n)) for n in (*dirs, *files)):
                return True
        return any(
            p.is_file() and p.stat().st_size > 0
            for p in (objects / "info" / n for n in ("alternates", "http-alternates"))
        )
    except OSError:
        return True


def confine_repository(root: Path, allowed_roots: list[Path] | None) -> GitRepo:
    """The repository behind `root`; RuntimeError unless its data is its own (blocking).

    `root` is the stored project root: resolved when registered, so anything that resolves
    elsewhere now is a link put in its place.

    `.git` is just a file or directory the owner controls and could point at another user's
    repository, so with allowed roots configured it must belong to `root` or one of its
    parents, be that directory's own work tree (`core.worktree` may not widen it), lie inside an
    allowed root, and borrow no objects from elsewhere. Run later git calls
    under `pinned_repo` with the result, so that they read what was checked here.
    """
    repo = find_repository(root)
    if allowed_roots is None:
        return repo
    common = repo.common_dir
    if (
        root.resolve() != root
        or common.parent not in (root, *root.parents)
        or repo.work_tree != common.parent
        or not _within(common, allowed_roots)
        or not _within(repo.git_dir, allowed_roots)
        or _borrows_objects(common / "objects")
    ):
        raise RuntimeError(f"git directory {common} is not the project's own")
    return repo
