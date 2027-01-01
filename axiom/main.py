"""FastAPI application entry point — wires routers, CORS, WebSocket, lifespan (PRD §7.7)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from axiom import __version__
from axiom.api import analysis, auth, fs, graph, health, insights, patches, projects, search
from axiom.api.deps import get_owned_project
from axiom.core import database
from axiom.core.config import configure_logging, get_settings
from axiom.core.security import (
    BindGuardMiddleware,
    authenticate_token,
    ensure_local_user,
    validate_startup,
)
from axiom.core.websocket import manager
from axiom.services import graph_store

_boot = get_settings()
configure_logging(_boot.log_level)
logger = logging.getLogger("axiom")

WS_AUTH_TIMEOUT = 5.0
WS_UNAUTHORIZED, WS_FORBIDDEN, WS_NOT_FOUND = 4401, 4403, 4404
WS_ROOT_DISALLOWED = 4430  # signed in and owner, but the project root is no longer allowed


class _ProbeAwareTrustedHost(TrustedHostMiddleware):
    """Host check that exempts /health and /ready (k8s probes send the pod IP as Host)."""

    async def __call__(self, scope, receive, send) -> None:  # type: ignore[no-untyped-def]
        if scope["type"] == "http" and scope.get("path") in {"/health", "/ready"}:
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup/shutdown hooks (PRD §7.7 startup sequence)."""
    settings = get_settings()
    validate_startup(settings, settings.host)  # raises RuntimeError on unsafe config
    logger.info(
        "AXIOM v%s starting — embed=%s eBPF=%s air_gapped=%s auth=%s jwt=%s",
        __version__,
        settings.embed_provider,
        settings.ebpf_available,
        settings.air_gapped,
        "required" if settings.auth_required else "OFF (loopback only)",
        settings.jwt_algorithm,
    )
    if not settings.use_rs256:
        logger.warning("Using a per-process HS256 dev secret; tokens do not survive restarts.")
    with database.single_process_lock():  # raises if another process serves this SQLite file
        if not settings.auth_required:
            async with database.AsyncSessionLocal() as db:
                await ensure_local_user(db)
                await db.commit()
        # Warm the analysis worker (loads the parser).
        from axiom.workers.analysis_worker import get_worker

        worker = get_worker()
        yield
        logger.info("AXIOM shutting down.")
        await worker.aclose()
        await database.engine.dispose()


app = FastAPI(
    title="AXIOM",
    description="Semantic Runtime Code Intelligence Platform",
    version=__version__,
    lifespan=lifespan,
)

# Auth uses bearer headers, not cookies, so credentials mode is not needed.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_boot.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
    expose_headers=["X-Total-Count", "X-Graph-Version"],
)

# Added last = outermost: bind check runs first, then Host validation (DNS rebinding).
app.add_middleware(_ProbeAwareTrustedHost, allowed_hosts=_boot.host_list)
app.add_middleware(BindGuardMiddleware)

# ── REST routers ─────────────────────────────────────────
app.include_router(health.router)  # /health, /ready, /metrics
API = "/api/v1"
app.include_router(auth.router, prefix=API)  # /api/v1/auth/*
app.include_router(projects.router, prefix=API)  # /api/v1/projects/*
app.include_router(analysis.router, prefix=API)  # /api/v1/analyze/*
app.include_router(graph.router, prefix=API)  # /api/v1/graph/*
app.include_router(patches.router, prefix=API)  # /api/v1/patches/*
app.include_router(insights.router, prefix=API)  # /api/v1/insights/*
app.include_router(search.router, prefix=API)  # /api/v1/search/*
app.include_router(fs.router, prefix=API)  # /api/v1/fs/*


@app.get("/")
async def root() -> dict[str, str]:
    """Service banner."""
    return {"name": "AXIOM", "version": __version__, "docs": "/docs"}


# ── WebSocket (PRD §7.8) ─────────────────────────────────
async def _ws_first_token(websocket: WebSocket) -> str:
    """Read the `{"type":"auth","token":...}` first frame; '' if missing/malformed/late."""
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), WS_AUTH_TIMEOUT)
        frame = json.loads(raw)
    except (TimeoutError, json.JSONDecodeError, WebSocketDisconnect):
        return ""
    if isinstance(frame, dict) and frame.get("type") == "auth":
        return str(frame.get("token", ""))
    return ""


async def _ws_authorize(websocket: WebSocket, project_id: str) -> bool:
    """Authenticate and check project ownership; closes with 4401/4404/4430 on failure."""
    settings = get_settings()
    async with database.AsyncSessionLocal() as db:
        try:
            if settings.auth_required:
                token = await _ws_first_token(websocket)
                user = await authenticate_token(token, settings, db) if token else None
                if user is None:
                    await websocket.close(code=WS_UNAUTHORIZED)
                    return False
            else:
                from axiom.core.security import CurrentUser

                user = CurrentUser(await ensure_local_user(db))
            await get_owned_project(project_id, user, db)
            await db.commit()
        except HTTPException as exc:
            codes = {403: WS_ROOT_DISALLOWED, 404: WS_NOT_FOUND}
            code = codes.get(exc.status_code, WS_UNAUTHORIZED)
            await websocket.close(code=code)
            return False
    return True


@app.websocket("/ws/{project_id}")
async def websocket_endpoint(websocket: WebSocket, project_id: str) -> None:
    """Real-time channel: first-frame auth (no URL token: it leaks into logs), ownership, ping."""
    await websocket.accept()
    origin = websocket.headers.get("origin")
    if origin and origin not in get_settings().cors_origins:
        await websocket.close(code=WS_FORBIDDEN)
        return
    try:
        if not await _ws_authorize(websocket, project_id):
            return
        await manager.connect(project_id, websocket, accept=False)
        # what a client compares its pages with: events sent before now are lost to it
        version = await graph_store.db_version(project_id) or 0
        await websocket.send_json({"type": "ready", "version": version})
        while True:
            try:
                msg = json.loads(await websocket.receive_text())
            except json.JSONDecodeError:
                continue  # malformed frames are ignored
            if isinstance(msg, dict) and msg.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except (RuntimeError, OSError) as exc:  # socket already closed / transport error
        logger.debug("WS %s ended: %s", project_id, exc)
    finally:
        await manager.disconnect(project_id, websocket)
