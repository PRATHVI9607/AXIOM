"""eBPF runtime tracer client (PRD §7.3).

The actual kernel probing happens in a SEPARATE privileged daemon
(`axiom.workers.ebpf_worker`) running in WSL/Linux (Critical Rule #2). This
service is a thin async CLIENT that pulls captured RuntimeEvents from that
daemon over localhost and aggregates per-function feature counts for the GNN.

If the daemon is unreachable (not started, no WSL, no capabilities) the service
reports unavailable and returns zeroed features so the platform keeps running in
static-only mode (Critical Rule #7) — a required safety net, not the happy path.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from axiom.core import tracer_protocol
from axiom.core.config import Settings, get_settings
from axiom.services.gnn_service import (
    SHARES_SYSCALL_PATTERN,
    TOUCHES_SAME_FILE,
    GraphEdge,
)

logger = logging.getLogger(__name__)

AVAILABILITY_TTL_S = 5.0


@dataclass
class RuntimeEvent:
    """A single captured kernel event (PRD §7.3 data structure)."""

    event_type: str
    pid: int
    tid: int
    timestamp_ns: int
    comm: str = ""
    arg: str = ""
    function_stack: list[str] = field(default_factory=list)
    args: dict[str, Any] = field(default_factory=dict)
    resolved_function_id: str | None = None


class EbpfTracerClient:
    """Connects to the WSL tracer daemon and exposes recent runtime events."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._last_ok = False
        self._avail: tuple[float, bool] = (0.0, False)  # (monotonic time, result)
        # ((mtime_ns, inode, size) of the token file, token read from it)
        self._token: tuple[tuple[int, int, int] | None, str] = (None, "")

    def _load_token(self) -> str:
        """Current token; the file is re-read only after it changes. Blocking: run off-loop."""
        s = self.settings
        if s.ebpf_token:
            return s.ebpf_token
        try:
            st = s.ebpf_token_file.stat()
        except OSError:
            return ""
        key = (st.st_mtime_ns, st.st_ino, st.st_size)
        if key != self._token[0]:
            self._token = (key, s.tracer_token)
        return self._token[1]

    @property
    def _addr(self) -> tuple[str, int]:
        s = self.settings
        return s.ebpf_tracer_host, s.ebpf_tracer_port

    @property
    def enabled(self) -> bool:
        return self.settings.ebpf_enabled

    async def fetch_events(
        self,
        timeout: float = 2.0,  # noqa: ASYNC109 - bounds connect and read separately
    ) -> list[RuntimeEvent]:
        """Pull the tracer's current ring buffer. Returns [] if daemon is down."""
        events: list[RuntimeEvent] = (await self._fetch(timeout)).get("events", [])
        return events

    async def _fetch(self, timeout: float) -> dict[str, Any]:  # noqa: ASYNC109
        """The daemon's reply (``events`` as RuntimeEvents, optional ``histograms``), {} if down."""
        return await self._request("events", timeout)

    async def _request(self, command: str, timeout: float) -> dict[str, Any]:  # noqa: ASYNC109
        """Reply to ``command``, {} if the daemon is down.

        Nothing is accepted from a listener that has not proved it holds the token."""
        if not self.enabled:
            return {}
        loop = asyncio.get_running_loop()
        token = await loop.run_in_executor(None, self._load_token)
        if not token:  # never started with `axiom trace` and none configured
            self._last_ok = False
            return {}
        try:
            data = await tracer_protocol.request(*self._addr, token, command, timeout)
            payload = await loop.run_in_executor(None, self._decode, data)
        except (TimeoutError, OSError, ValueError) as exc:  # ValueError: bad proof/JSON/too long
            if self._last_ok:  # only log the transition to down, avoid spam
                logger.warning("eBPF tracer unreachable, static-only mode: %s", exc)
            self._last_ok = False
            return {}
        self._last_ok = True
        return payload

    def _decode(self, data: bytes) -> dict[str, Any]:
        """Reply bytes to payload with mapped events. CPU-bound: run off-loop."""
        payload = tracer_protocol.decode_reply(data)
        if "events" in payload:
            payload["events"] = [self._to_event(e) for e in payload["events"]]
        return payload

    async def is_available(self) -> bool:
        """True if the tracer daemon answered a real request within the last 5 s (cached)."""
        if not self.enabled:
            return False
        now = time.monotonic()
        if now - self._avail[0] < AVAILABILITY_TTL_S:
            return self._avail[1]
        await self._request("ping", 1.0)  # not "events": no need to ship and parse the ring
        self._avail = (now, self._last_ok)
        return self._last_ok

    @staticmethod
    def _to_event(raw: dict[str, Any]) -> RuntimeEvent:
        return RuntimeEvent(
            event_type=raw.get("event_type", "unknown"),
            pid=int(raw.get("pid", 0)),
            tid=int(raw.get("tid", 0)),
            timestamp_ns=int(raw.get("timestamp_ns", 0)),
            comm=raw.get("comm", ""),
            arg=raw.get("arg", ""),
        )

    async def summarize(self) -> dict[str, dict[str, Any]]:
        """Aggregate live events into per-command runtime feature counts.

        Keyed by process `comm`; the analysis worker maps these onto function IDs
        once PID→function resolution (DWARF, Phase 1C) is wired in.
        """
        payload = await self._fetch(2.0)
        events: list[RuntimeEvent] = payload.get("events", [])
        hists = payload.get("histograms")
        summary: dict[str, dict[str, Any]] = {}
        for e in events:
            bucket = summary.setdefault(
                e.comm,
                {
                    "syscall_count": 0,
                    "file_access_count": 0,
                    "net_connect_count": 0,
                    "spawn_count": 0,
                    "priv_esc_count": 0,
                    "top_paths": [],
                    "open_paths": [],
                },
            )
            bucket["syscall_count"] += 1
            if e.event_type == "file_open":
                bucket["file_access_count"] += 1
                if e.arg and e.arg not in bucket["top_paths"] and len(bucket["top_paths"]) < 5:
                    bucket["top_paths"].append(e.arg)
                if e.arg and e.arg not in bucket["open_paths"] and len(bucket["open_paths"]) < 64:
                    bucket["open_paths"].append(e.arg)
            elif e.event_type == "net_connect":
                bucket["net_connect_count"] += 1
            elif e.event_type == "process_spawn":
                bucket["spawn_count"] += 1
            elif e.event_type == "privilege":
                bucket["priv_esc_count"] += 1
        if isinstance(hists, dict):  # daemons that report a syscall-category histogram
            for comm, h in hists.items():
                if comm in summary and isinstance(h, dict):
                    summary[comm]["syscall_hist"] = {
                        str(k): int(v) for k, v in h.items() if isinstance(v, (int, float))
                    }
        return summary


def _cos(a: dict[str, int], b: dict[str, int]) -> float:
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na = sum(v * v for v in a.values()) ** 0.5
    nb = sum(v * v for v in b.values()) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def runtime_edges(
    mapped: dict[str, dict[str, Any]], threshold: float = 0.8, max_edges: int = 2000
) -> list[GraphEdge]:
    """Relation edges between functions mapped to *different* processes.

    TOUCHES_SAME_FILE joins functions whose processes opened a common path;
    SHARES_SYSCALL_PATTERN joins those whose syscall-category histograms have cosine
    similarity >= ``threshold``. Needs ``open_paths`` / ``syscall_hist`` in the runtime data,
    so it yields nothing without a tracer reporting them. At most ``max_edges`` per type.
    """
    procs: dict[int, tuple[dict[str, Any], list[str]]] = {}
    for fid, rt in mapped.items():
        procs.setdefault(id(rt), (rt, []))[1].append(fid)
    items = [(rt, sorted(fids)) for rt, fids in procs.values()]

    def share_path(a: dict[str, Any], b: dict[str, Any]) -> bool:
        return bool(set(a.get("open_paths") or ()) & set(b.get("open_paths") or ()))

    def similar_hist(a: dict[str, Any], b: dict[str, Any]) -> bool:
        return _cos(a.get("syscall_hist") or {}, b.get("syscall_hist") or {}) >= threshold

    out: list[GraphEdge] = []
    for kind, related in (
        (TOUCHES_SAME_FILE, share_path),
        (SHARES_SYSCALL_PATTERN, similar_hist),
    ):
        n = 0
        for i, (a, fa) in enumerate(items):
            for b, fb in items[i + 1 :]:
                if n >= max_edges or not related(a, b):
                    continue
                for u in fa:
                    for v in fb:
                        if n < max_edges:
                            lo, hi = sorted((u, v))
                            out.append(GraphEdge(lo, hi, kind))
                            n += 1
    return out


_client: EbpfTracerClient | None = None


def get_tracer() -> EbpfTracerClient:
    global _client
    if _client is None:
        _client = EbpfTracerClient()
    return _client
