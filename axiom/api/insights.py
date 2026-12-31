"""Code-insights API: dead code, cycles, hotspots, modules, clones, test impact (LRU-cached)."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from collections import OrderedDict
from collections.abc import Callable
from contextlib import nullcontext
from operator import itemgetter
from pathlib import Path
from typing import Any, TypeVar, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from axiom.api.deps import (
    confine_repository,
    get_owned_project,
    list_query,
    resolve_in_project,
)
from axiom.cli import (
    GitRepo,
    failed_files,
    impact_inputs,
    is_test_path,
    load_project,
    merge_base,
    pinned_repo,
    untrusted_repo,
)
from axiom.core import sandbox
from axiom.core.config import Settings, get_settings
from axiom.core.safe_open import ProjectDir, read_beneath
from axiom.models.api_models import ImpactRequest
from axiom.models.db_models import Project
from axiom.services import coverage_select, insights
from axiom.services.ast_service import EXT_TO_LANG, MAX_FILE_BYTES, ParsedFunction
from axiom.services.gnn_service import IntentGraph
from axiom.services.insights_view import (
    changed_ids,
    present_clones,
    present_cycles,
    present_dead,
    present_impact,
    present_paths,
    stripper,
)
from axiom.services.paging import ListQuery, paginate
from axiom.workers.analysis_worker import get_worker

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/insights", tags=["insights"])

MAX_IMPORT_FILES = 2000
CACHE_SIZE = 64
_RANK = {"low": 0, "medium": 1, "high": 2}
T = TypeVar("T")
NO_SANDBOX_REASON = (
    "`base` is disabled: a server with authentication has several users and must sandbox git, "
    "which needs AXIOM_ALLOWED_ROOTS and Linux with Landlock (kernel 5.13 or newer, not "
    "blocked by seccomp). Send the request without `base` to run all tests."
)
NO_BASE_REASON = (
    "No `base` git ref given, so deleted functions and module-level changes cannot be seen. "
    'Send `base` (for example "HEAD" or "origin/main") for a precise selection.'
)
_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_PENDING: dict[tuple[Any, ...], asyncio.Future[Any]] = {}
TOTAL_HEADER = "X-Total-Count"


# ── loading + cache ─────────────────────────────────────────────────────────
async def _load(project: Project) -> tuple[IntentGraph, list[ParsedFunction]]:
    """Graph and parsed functions of a project; 409 when it has not been analyzed yet."""
    worker = get_worker()
    snap = await worker.ensure_snapshot(project.id)
    if snap is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "No graph — run analysis first")
    return snap


async def _cached(
    project: Project,
    endpoint: str,
    params: tuple[Any, ...],
    compute: Callable[[IntentGraph, list[ParsedFunction]], T],
) -> T:
    """LRU(64) keyed by (project, graph.version, endpoint, params); computed in an executor."""
    graph, functions = await _load(project)
    key = (project.id, graph.version, endpoint, params)
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return cast(T, _CACHE[key])
    pending = _PENDING.get(key)
    if pending is None:  # one computation however many requests (or retries) want it
        pending = asyncio.get_running_loop().run_in_executor(None, compute, graph, functions)
        _PENDING[key] = pending
        pending.add_done_callback(lambda done: _store(key, done))
    # shielded: a client that gives up must not cancel the work others are waiting for
    return cast(T, await asyncio.shield(pending))


def _store(key: tuple[Any, ...], done: asyncio.Future[Any]) -> None:
    _PENDING.pop(key, None)
    if done.cancelled() or done.exception() is not None:
        return
    _CACHE[key] = done.result()
    while len(_CACHE) > CACHE_SIZE:
        _CACHE.popitem(last=False)


async def _page(
    response: Response,
    rows: list[dict[str, Any]],
    query: ListQuery,
    *,
    text: Callable[[dict[str, Any]], str],
    keys: dict[str, Callable[[dict[str, Any]], Any]],
) -> list[dict[str, Any]]:
    """One page of a bare-list endpoint; the number of matches goes in `X-Total-Count`."""
    page, total = await asyncio.get_running_loop().run_in_executor(
        None, lambda: paginate(rows, query, text=text, keys=keys)
    )
    response.headers[TOTAL_HEADER] = str(total)
    return page


def _unused_imports(project: Project, functions: list[ParsedFunction]) -> list[dict[str, Any]]:
    """Unused imports of up to 2,000 Python files, read only through resolve_in_project."""
    root = Path(project.root_path).resolve()
    out: list[dict[str, Any]] = []
    for fp in sorted({f.file_path for f in functions if f.language == "python"})[:MAX_IMPORT_FILES]:
        try:
            path = resolve_in_project(project, fp)
            rel = os.path.relpath(path, project.root_path)
            raw = read_beneath(project.root_path, rel, MAX_FILE_BYTES)
        except (HTTPException, OSError):
            continue  # moved/unreadable/outside the root: simply not analysed
        rel = path.relative_to(root).as_posix() if Path(fp).is_absolute() else fp
        out.extend(insights.unused_imports(raw.decode("utf-8", errors="replace"), "python", rel))
    return out


# ── routes ──────────────────────────────────────────────────────────────────
@router.get("/{project_id}")
async def get_summary(
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> dict[str, Any]:
    """Headline counts of every insight."""
    root = project.root_path
    return await _cached(
        project,
        "summary",
        (include_guessed,),
        lambda g, f: insights.summary(g, f, root=root, include_guessed=include_guessed),
    )


_DEAD_SECTIONS = ("functions", "unused_imports", "dead_files")


def _dead_page(full: dict[str, Any], keep: int, section: str, query: ListQuery) -> dict[str, Any]:
    out: dict[str, Any] = {"total": {}}
    for name in _DEAD_SECTIONS:
        rows: list[dict[str, Any]] = full[name]
        if name != "dead_files":
            rows = [r for r in rows if _RANK[r["confidence"]] >= keep]
        page, out["total"][name] = paginate(
            rows,
            query,
            text=lambda r: f"{r.get('qualified_name') or r.get('name') or ''} {r['file_path']}",
            keys={
                "confidence": lambda r: _RANK.get(r.get("confidence", "low"), 0),
                "file": lambda r: r["file_path"],
                "name": lambda r: str(r.get("qualified_name") or r.get("name") or "").lower(),
            },
        )
        out[name] = page if section in ("all", name) else []
    return out


@router.get("/{project_id}/deadcode")
async def get_deadcode(
    min_confidence: str = Query("low", pattern="^(high|medium|low)$"),
    section: str = Query("all", pattern="^(all|functions|unused_imports|dead_files)$"),
    sort: str = Query("", pattern="^(confidence|file|name)?$"),
    listing: ListQuery = Depends(list_query),
    project: Project = Depends(get_owned_project),
) -> dict[str, Any]:
    """Dead functions, unused imports and fully dead files (filtered by confidence).

    `limit`/`offset`, `q` and `sort` apply to each list; `total` counts its matches.
    """
    root = project.root_path

    def compute(g: IntentGraph, fns: list[ParsedFunction]) -> dict[str, Any]:
        dead = insights.dead_code(g, fns, root=root)
        return {
            "functions": present_dead(dead, fns),
            "unused_imports": _unused_imports(project, fns),
            "dead_files": insights.dead_files(g, fns, dead, root=root),
        }

    full = await _cached(project, "deadcode", (), compute)
    query = listing.model_copy(update={"sort": sort})
    return await asyncio.get_running_loop().run_in_executor(
        None, _dead_page, full, _RANK[min_confidence], section, query
    )


@router.get("/{project_id}/cycles")
async def get_cycles(
    response: Response,
    sort: str = Query("", pattern="^(size|edges)?$"),
    listing: ListQuery = Depends(list_query),
    level: str = Query("file", pattern="^(file|function)$"),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Import/call cycles with the shortest example path and where to cut."""
    root = project.root_path
    rows = await _cached(
        project,
        "cycles",
        (level, include_guessed),
        lambda g, f: present_cycles(
            insights.cycles(g, level=level, include_guessed=include_guessed), level, root
        ),
    )
    return await _page(
        response,
        rows,
        listing.model_copy(update={"sort": sort}),
        text=lambda c: " ".join(c["nodes"]),
        keys={"size": lambda c: c["size"], "edges": lambda c: c["edges"]},
    )


@router.get("/{project_id}/hotspots")
async def get_hotspots(
    response: Response,
    sort: str = Query("", pattern="^(score|pagerank|betweenness|risk_score|fan_in|fan_out|name)?$"),
    listing: ListQuery = Depends(list_query),
    top: int = Query(20, ge=1, le=500),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Most central, most risky functions."""
    root = project.root_path
    rows = await _cached(
        project,
        "hotspots",
        (top, include_guessed),
        lambda g, f: present_paths(
            insights.hotspots(g, top=top, include_guessed=include_guessed), root, "file_path"
        ),
    )
    numeric = ("score", "pagerank", "betweenness", "risk_score", "fan_in", "fan_out")
    return await _page(
        response,
        rows,
        listing.model_copy(update={"sort": sort}),
        text=lambda h: f"{h['name']} {h['file_path']}",
        keys={"name": lambda h: h["name"].lower(), **{k: itemgetter(k) for k in numeric}},
    )


@router.get("/{project_id}/articulation")
async def get_articulation(
    top: int = Query(50, ge=1, le=500),
    include_guessed: bool = Query(False, description="Also use guessed call edges"),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Functions whose removal splits the graph."""
    root = project.root_path
    return await _cached(
        project,
        "articulation",
        (top, include_guessed),
        lambda g, f: present_paths(
            insights.articulation_points(g, top=top, include_guessed=include_guessed),
            root,
            "file_path",
        ),
    )


def _module_page(full: dict[str, Any], query: ListQuery) -> dict[str, Any]:
    nodes, total = paginate(
        full["nodes"],
        query,
        text=lambda n: n["file"],
        keys={
            "coupling": lambda n: n["fan_in"] + n["fan_out"],
            "instability": lambda n: n["instability"],
            "functions": lambda n: n["functions"],
            "file": lambda n: n["file"],
        },
    )
    if query.limit is None:
        return {**full, "nodes": nodes, "total": total}
    shown = {n["file"] for n in nodes}
    edges = [e for e in full["edges"] if e["source"] in shown and e["target"] in shown]
    return {"nodes": nodes, "edges": edges, "packages": {"nodes": [], "edges": []}, "total": total}


@router.get("/{project_id}/modules")
async def get_modules(
    sort: str = Query("", pattern="^(coupling|instability|functions|file)?$"),
    listing: ListQuery = Depends(list_query),
    project: Project = Depends(get_owned_project),
) -> dict[str, Any]:
    """File- and package-level dependency graph with instability.

    With `limit`, only that page of files, the edges among them and no package rollup.
    """
    root = project.root_path
    full = await _cached(
        project, "modules", (), lambda g, f: insights.modules(g, root=root, functions=f)
    )
    query = listing.model_copy(update={"sort": sort})
    return await asyncio.get_running_loop().run_in_executor(None, _module_page, full, query)


@router.get("/{project_id}/clones")
async def get_clones(
    response: Response,
    min_tokens: int = Query(40, ge=10, le=5000),
    sort: str = Query("", pattern="^(members|tokens|similarity)?$"),
    member_limit: int | None = Query(None, ge=2, le=1000, description="Cap members per group"),
    listing: ListQuery = Depends(list_query),
    project: Project = Depends(get_owned_project),
) -> list[dict[str, Any]]:
    """Duplicate / near-duplicate function groups, members carrying their source."""
    root = project.root_path
    rows = await _cached(
        project,
        "clones",
        (min_tokens,),
        lambda g, f: present_clones(insights.clones(f, min_tokens=min_tokens), f, root),
    )
    page = await _page(
        response,
        rows,
        listing.model_copy(update={"sort": sort}),
        text=lambda g: " ".join(f"{m['name']} {m['file_path']}" for m in g["members"]),
        keys={
            "members": lambda g: len(g["members"]),
            "tokens": lambda g: g["tokens"],
            "similarity": lambda g: g["similarity"],
        },
    )
    if member_limit is None:
        return page
    return [
        {**g, "member_count": len(g["members"]), "members": g["members"][:member_limit]}
        for g in page
    ]


def _rule_files(root: Path, work_tree: Path) -> list[Path]:
    """The `.gitignore` and `.gitattributes` git applies to `root` from the directories above it.

    Links are left out: git does not follow them in a work tree.
    """
    above = [d for d in root.parents if d.is_relative_to(work_tree)]
    found = (d / name for d in above for name in (".gitignore", ".gitattributes"))
    return [p for p in found if p.is_file() and not p.is_symlink()]


def _unusable(base: str, exc: RuntimeError) -> HTTPException:
    """422 for a `base` git cannot compare with; the details go to the log only."""
    logger.info("impact vs %r failed: %s", base, exc)
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        "Cannot compare with `base`: unknown git ref, or no usable git repository",
    )


def _recorded_coverage(root: str) -> coverage_select.Recorded | str:
    """The project's `.coverage`, or why it cannot be used. Never follows it out of the root."""
    name = coverage_select.DATA_NAME
    try:
        with ProjectDir(root) as tree:
            data = tree.read(name, coverage_select.MAX_DATA_BYTES)
            sidecar = tree.read(
                name + coverage_select.SIDECAR_SUFFIX, coverage_select.MAX_SIDECAR_BYTES
            )
        return coverage_select.load(data, sidecar)
    except OSError as exc:
        if exc.errno == errno.EFBIG:
            return coverage_select.TOO_LARGE
        logger.info("coverage of %s not readable: %s", root, exc)
        return "no readable .coverage and sidecar in the project root"
    except coverage_select.CoverageUnusable as exc:
        return str(exc)


@router.post("/{project_id}/impact")
async def post_impact(
    body: ImpactRequest,
    project: Project = Depends(get_owned_project),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Tests that exercise a change (not cached: the input varies).

    With `base`, the working tree is parsed and compared with that git ref exactly like
    `axiom impact`; 422 if git cannot do that. Without it the last analysis is used and any
    changed source file means `run_all`, with the `reason`.

    With auth on, everything that reads the project for `base` runs in a Landlock sandbox
    limited to the project root, its git data and the ignore and attribute files above it; 501 if
    the server cannot provide one.
    With auth off there is a single local user and nobody to protect from.

    `coverage` adds the tests whose recorded coverage touches the change; `coverage.reason` says
    why it could not be used. Each test lists its `sources` (static, coverage).
    """
    no_sandbox = HTTPException(status.HTTP_501_NOT_IMPLEMENTED, NO_SANDBOX_REASON)
    # behind a reverse proxy a multi-user server listens on loopback: auth is what tells
    confinable = sandbox.available() and bool(settings.allowed_root_list)
    if body.base is not None and settings.auth_required and not confinable:
        raise no_sandbox
    snapshot = await _load(project) if body.base is None else None
    root = project.root_path

    def compute(repo: GitRepo | None) -> dict[str, Any]:
        before: dict[str, str | None] | None = None
        failed: list[tuple[str, str]] = []
        commit: str | None = None
        if snapshot is None:
            assert body.base is not None and repo is not None
            try:
                with untrusted_repo(), pinned_repo(repo):
                    changes, before = impact_inputs(Path(root), body.base, body.changed_files)
                    commit = merge_base(Path(root), body.base)
            except RuntimeError as exc:
                raise _unusable(body.base, exc) from exc
            with untrusted_repo():  # not pinned: discovery visits submodules too
                functions, graph = load_project(Path(root), failed=failed, canonical_root=True)
        else:
            graph, functions = snapshot
            changes = dict.fromkeys(body.changed_files)  # names only: no lines, no old source

        def is_test(path: str) -> bool:
            return is_test_path(stripper(root)(path))

        ids = changed_ids(
            functions,
            changes,
            set(body.changed_function_ids),
            root,
            is_test=is_test,
            base=before,
        )
        res = present_impact(insights.test_impact(graph, functions, ids, is_test=is_test), root)
        recorded: coverage_select.Recorded | str | None = None
        wanted = body.coverage and body.base is not None
        if body.coverage and not wanted:
            recorded = "coverage needs `base` to tell which commit changed"
        with coverage_select.slot() if wanted else nullcontext(False) as free:
            if wanted:  # parsed here: inside the sandbox whenever there is one
                recorded = _recorded_coverage(root) if free else coverage_select.BUSY
            res = coverage_select.apply(
                res, recorded, commit, functions, ids, before or {}, root=root, is_test=is_test
            )
            recorded = None  # the loaded data must be gone before the place is given up
        res["reason"] = None
        if body.base is None and any(
            Path(f).suffix.lower() in EXT_TO_LANG for f in body.changed_files
        ):
            res["run_all"], res["reason"] = True, NO_BASE_REASON
        if failed:  # the graph has holes: no selection from it can be trusted
            res["failed_files"], res["run_all"] = failed_files(failed, Path(root)), True
        names = {
            f.id: f"{f.function_name} in {stripper(root)(f.file_path)}:{f.start_line}"
            for f in functions
        }
        res["unmapped_names"] = [names.get(u, u) for u in res["unmapped"]]
        return res

    def run() -> dict[str, Any]:
        if body.base is None:
            return compute(None)
        allowed = settings.allowed_roots_for(project.owner_id)
        try:
            with untrusted_repo():
                repo = confine_repository(Path(root), allowed)
        except RuntimeError as exc:
            raise _unusable(body.base, exc) from exc
        if not settings.auth_required:
            return compute(repo)
        try:
            # not the work tree: it can be a parent holding other users' directories
            grant = [Path(root), repo.git_dir, repo.common_dir]
            rules = _rule_files(Path(root), repo.work_tree)  # else the file set differs
            return sandbox.run_sandboxed(lambda: compute(repo), grant, files=rules)
        except sandbox.PathChanged as exc:
            raise _unusable(body.base, exc) from exc
        except sandbox.SandboxError as exc:
            logger.error("sandbox setup failed: %s", exc)
            raise no_sandbox from exc

    return await asyncio.get_running_loop().run_in_executor(None, run)
