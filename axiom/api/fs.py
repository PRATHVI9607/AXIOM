"""Folder browser: lists sub-directories inside the allowed roots for the project picker."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, status

from axiom.core.config import Settings
from axiom.core.security import CurrentUser, app_settings, get_current_user
from axiom.models.api_models import FsDir, FsDirs

router = APIRouter(prefix="/fs", tags=["fs"])

MAX_DIRS = 500
SKIP_DIRS = {"node_modules", "__pycache__", "venv"}


def _list_dirs(path: Path, root: Path) -> list[FsDir]:
    """Visible sub-directories of `path` that resolve inside `root`, sorted, capped."""
    out: list[FsDir] = []
    try:
        entries = list(path.iterdir())
    except PermissionError:
        return out
    for entry in entries:
        if entry.name.startswith(".") or entry.name in SKIP_DIRS:
            continue
        try:
            real = entry.resolve()
            if entry.is_dir() and real.is_relative_to(root):
                out.append(FsDir(name=entry.name, path=str(real)))
        except (OSError, RuntimeError):  # permission denied, broken link, symlink loop
            continue
    out.sort(key=lambda d: d.name.lower())
    return out[:MAX_DIRS]


def _browse(path: str | None, roots: list[Path]) -> FsDirs:
    """Validate `path` against `roots` and list it (blocking; run in an executor)."""
    if not roots:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "no allowed root for this user")
    # with no path, open the first root that exists (a `{user}` directory may not have been made)
    target = Path(path).expanduser() if path else next(filter(Path.is_dir, roots), roots[0])
    if not target.is_absolute():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "path must be absolute")
    target = target.resolve()
    root = next((r for r in roots if target.is_relative_to(r)), None)
    if root is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "path is outside the allowed roots")
    if not target.is_dir():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "path is not an existing directory")
    return FsDirs(
        path=str(target),
        parent=None if target == root else str(target.parent),
        dirs=_list_dirs(target, root),
        roots=[str(r) for r in roots],
    )


@router.get("/dirs", response_model=FsDirs)
async def list_dirs(
    path: str | None = Query(None, max_length=4096),
    user: CurrentUser = Depends(get_current_user),
    settings: Settings = Depends(app_settings),
) -> FsDirs:
    """List directories (never files) under `path`, confined to the allowed roots."""

    def browse() -> FsDirs:
        roots = settings.allowed_roots_for(user.user_id)
        return _browse(path, [Path.home().resolve()] if roots is None else roots)

    return await asyncio.get_running_loop().run_in_executor(None, browse)
