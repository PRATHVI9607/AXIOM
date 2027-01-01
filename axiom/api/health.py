"""Health, readiness and metrics endpoints (PRD §8, unauthenticated)."""

from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Depends, Response, status

from axiom import __version__
from axiom.core import database
from axiom.core.config import Settings
from axiom.core.security import app_settings
from axiom.models.api_models import HealthResponse, ReadyResponse
from axiom.services.ebpf_service import get_tracer

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

_EBPF_TTL = 5.0
_ebpf_cache: tuple[float, bool] = (0.0, False)


async def _ebpf_available(settings: Settings) -> bool:
    """Real probe of the tracer daemon, cached for 5 s so /health stays cheap."""
    global _ebpf_cache
    if not settings.ebpf_enabled:
        return False
    now = time.monotonic()
    if now - _ebpf_cache[0] < _EBPF_TTL:
        return _ebpf_cache[1]
    ok = await get_tracer().is_available()
    _ebpf_cache = (now, ok)
    return ok


@router.get("/health", response_model=HealthResponse)
async def health(settings: Settings = Depends(app_settings)) -> HealthResponse:
    """Liveness plus subsystem status; `ebpf_available` reflects a real tracer probe."""
    db_ok = await database.ping()
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        version=__version__,
        database=db_ok,
        ebpf_available=await _ebpf_available(settings),
        embed_provider=settings.embed_provider,
        air_gapped=settings.air_gapped,
    )


@router.get("/ready", response_model=ReadyResponse)
async def ready(response: Response) -> ReadyResponse:
    """Readiness: DB + worker up (model_loaded is informational); 503 otherwise."""
    db_ok = await database.ping()
    model_loaded = worker_ok = False
    try:
        from axiom.workers.analysis_worker import get_worker

        worker = get_worker()
        worker_ok = True
        model_loaded = bool(getattr(worker.gnn, "_model_ready", False))
    except (ImportError, RuntimeError, OSError, ValueError) as exc:
        logger.warning("Worker not ready: %s", exc)
    is_ready = db_ok and worker_ok  # heuristic scorer is a valid fallback
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadyResponse(
        ready=is_ready,
        database=db_ok,
        model_loaded=model_loaded,
        worker=worker_ok,
        mode="multi-replica-safe" if database.is_postgres() else "single-process",
    )


@router.get("/metrics")
async def metrics() -> dict[str, str]:
    """Minimal liveness metric (cheap: no DB or probe work)."""
    return {"axiom_up": "1"}
