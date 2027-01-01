"""Patch endpoints (PRD §8.3) — generate, list, accept, reject patches."""

from __future__ import annotations

import asyncio
import codecs
import difflib
import errno
import hashlib
import logging
import os
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from axiom.api.deps import get_owned_project, resolve_in_project
from axiom.core.database import get_db, is_postgres
from axiom.core.safe_open import read_beneath
from axiom.models.api_models import PatchGenerateRequest, PatchOut
from axiom.models.db_models import Patch, Project
from axiom.services.ast_service import EXT_TO_LANG, MAX_FILE_BYTES
from axiom.services.patch_service import (
    PatchCandidate,
    PatchGenerationError,
    decode_source,
    get_patch_generator,
)

router = APIRouter(prefix="/patches", tags=["patches"])
logger = logging.getLogger(__name__)

# First key of the two-key advisory lock, so patch locks cannot collide with other lock users.
PATCH_LOCK_NAMESPACE = 0x415850

# (project, file) -> lock; an entry lives only while some request holds or awaits it.
_file_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()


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


async def _advisory_lock(db: AsyncSession, project_id: str, path: str) -> None:
    """Postgres lock on one (project, file), released when the transaction ends."""
    await db.execute(
        text("SELECT pg_advisory_xact_lock(:ns, hashtext(:k))"),
        {"ns": PATCH_LOCK_NAMESPACE, "k": f"{project_id}:{path}"},
    )


@asynccontextmanager
async def _file_lock(db: AsyncSession, project_id: str, path: str) -> AsyncIterator[None]:
    """Serialise generate per file and commit inside the lock, so the newest content wins.

    Without it two requests for different content delete each other's pending rows. SQLite is
    single-process (`database.single_process_lock`), so an asyncio.Lock covers it.
    """
    await db.commit()  # never wait for the lock while holding the auth lookup's write
    if is_postgres():
        await _advisory_lock(db, project_id, path)
        yield
        await db.commit()
        return
    lock = _file_locks.get((project_id, path))
    if lock is None:
        lock = _file_locks[project_id, path] = asyncio.Lock()
    async with lock:
        yield
        await db.commit()


def _bom_diff(code: str, patched: str, name: str) -> str:
    """Whole-file diff for a BOM file: the BOM stays on line 1 of both sides, as on disk."""
    old, new = (
        ("\ufeff" + (text if text.endswith("\n") else text + "\n")).splitlines(keepends=True)
        for text in (code, patched)
    )
    return "".join(difflib.unified_diff(old, new, f"a/{name}", f"b/{name}"))


async def _store(
    db: AsyncSession,
    project_id: str,
    path: str,
    digest: str,
    candidates: Sequence[PatchCandidate],
) -> list[PatchOut]:
    """Upsert one file's candidates and drop its other pending rows (they describe older content).

    The same content, pattern and line keep one row; its status survives while the patch does.
    """
    seen: Counter[tuple[str, int]] = Counter()
    out: list[PatchOut] = []
    for c in candidates:
        line = getattr(c, "line", None)
        nth = seen[c.pattern, line or 0]  # two findings of one pattern can share a line
        seen[c.pattern, line or 0] += 1
        key = "\0".join((project_id, path, digest, c.pattern, str(line), str(nth)))
        patch_id = str(uuid.uuid5(uuid.NAMESPACE_URL, key))
        patch = await db.get(Patch, patch_id)
        if patch is None:
            patch = Patch(id=patch_id, project_id=project_id, pattern=c.pattern, file_path=path)
            db.add(patch)
        elif (patch.patched_code, patch.diff) != (c.patched, getattr(c, "diff", None)):
            # A different patch than the one that was accepted or rejected.
            patch.status = "pending"
            patch.created_at = datetime.now(UTC)
        # Refreshed every time: a newer rule set or LLM may word the same finding differently.
        patch.line = line
        patch.original_code = c.original
        patch.patched_code = c.patched
        patch.confidence = c.confidence
        patch.verified = c.verified
        patch.test_results = c.test_results
        patch.diff = getattr(c, "diff", None)
        patch.description = getattr(c, "description", None)
        patch.source = getattr(c, "source", "template")
        await db.flush()
        await db.refresh(patch)
        out.append(_to_out(patch))
    await db.execute(
        delete(Patch).where(
            Patch.project_id == project_id,
            Patch.file_path == path,
            Patch.status == "pending",
            Patch.id.not_in([p.patch_id for p in out]),
        )
    )
    return out


@router.post("/{project_id}/generate", response_model=list[PatchOut])
async def generate_patches(
    body: PatchGenerateRequest,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> list[PatchOut]:
    """Detect risk patterns in a project file and persist verified patch candidates."""
    path = resolve_in_project(project, body.file_path)
    project_id, root = project.id, project.root_path  # read before a rollback expires them
    async with _file_lock(db, project_id, str(path)):  # held from before the read
        loop = asyncio.get_running_loop()
        try:
            raw = await loop.run_in_executor(
                None, lambda: read_beneath(root, os.path.relpath(path, root), MAX_FILE_BYTES)
            )
        except OSError as exc:
            if exc.errno == errno.EFBIG:
                raise HTTPException(413, "File too large to patch") from exc
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot read file") from exc
        code = decode_source(raw)
        language = EXT_TO_LANG.get(path.suffix.lower(), "python")
        generator = get_patch_generator()
        # project-relative in the diff headers, so `git apply` works from the root
        name = await loop.run_in_executor(
            None, lambda: path.relative_to(Path(root).resolve()).as_posix()
        )
        try:
            candidates = await loop.run_in_executor(
                None, lambda: generator.generate(code, file_path=name, language=language)
            )
        except PatchGenerationError as exc:  # leave the stored rows alone
            logger.exception("patch generation failed for %s", path)
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "Patch generation failed; see the server log. Existing patches are unchanged.",
            ) from exc
        if raw.startswith(codecs.BOM_UTF8):
            for c in candidates:
                if c.diff:
                    c.diff = _bom_diff(code, c.patched_file, name)
        digest = hashlib.sha256(raw).hexdigest()
        try:
            return await _store(db, project_id, str(path), digest, candidates)
        except IntegrityError:  # a concurrent request inserted the same rows first
            await db.rollback()
            if is_postgres():  # the rollback released it
                await _advisory_lock(db, project_id, str(path))
            return await _store(db, project_id, str(path), digest, candidates)


@router.get("/{project_id}", response_model=list[PatchOut])
async def list_patches(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db, scope="function"),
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
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PatchOut:
    """Fetch one patch (404 if it does not belong to this project)."""
    return _to_out(await _owned_patch(db, project.id, patch_id))


async def _set_status(db: AsyncSession, project: Project, patch_id: str, new: str) -> PatchOut:
    # One statement: a concurrent generate may delete the row at any moment.
    result = await db.execute(
        update(Patch)
        .where(Patch.id == patch_id, Patch.project_id == project.id)
        .values(status=new)
        .returning(Patch)
    )
    patch = result.scalar_one_or_none()
    if patch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patch not found")
    return _to_out(patch)


@router.post("/{project_id}/{patch_id}/accept", response_model=PatchOut)
async def accept_patch(
    patch_id: str,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PatchOut:
    """Mark a patch accepted."""
    return await _set_status(db, project, patch_id, "accepted")


@router.post("/{project_id}/{patch_id}/reject", response_model=PatchOut)
async def reject_patch(
    patch_id: str,
    project: Project = Depends(get_owned_project),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PatchOut:
    """Mark a patch rejected."""
    return await _set_status(db, project, patch_id, "rejected")
