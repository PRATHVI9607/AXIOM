"""Privileged eBPF tracer daemon — runs as root on Linux/WSL (PRD §7.3).

Loads ebpf/syscall_tracer.bpf.c via BCC, polls the perf buffer, and serves recent
events as one JSON line over a TCP socket that the API client reads. By default
it binds 127.0.0.1 only and traces only the invoking user's processes (SUDO_UID)
or an explicit --comm allowlist; tracing everything requires --all-users.
This is a SEPARATE process from the API (Critical Rule #2).

Normally started by `axiom trace`. By hand:

    sudo python3 -m axiom.workers.ebpf_worker --port 8770 [--comm python --comm node]
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import secrets
import signal
import socket
import stat
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from axiom.core.tracer_protocol import MAX_LINE, proof

logging.basicConfig(level=logging.INFO, format="%(asctime)s [ebpf] %(message)s")
logger = logging.getLogger(__name__)

BPF_SOURCE = Path(__file__).resolve().parent.parent / "ebpf" / "syscall_tracer.bpf.c"

ETYPE_NAMES = {1: "file_open", 2: "net_connect", 3: "process_spawn", 4: "privilege"}
HIST_NAMES = {0: "other", 1: "file", 2: "net", 3: "process", 4: "privilege"}


class RingBuffer:
    """Thread-safe fixed-size event ring (oldest dropped when full, per PRD §7.3)."""

    def __init__(self, maxlen: int = 10_000) -> None:
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def push(self, event: dict[str, Any]) -> None:
        """Append an event."""
        with self._lock:
            self._events.append(event)

    def snapshot(self, limit: int = 1000) -> list[dict[str, Any]]:
        """Most recent ``limit`` events."""
        with self._lock:
            return list(self._events)[-limit:]


def read_token_file(path: str, owner_uid: int) -> str:
    """Token from a private file: regular, not a symlink, mode 0600, owned by ``owner_uid``/root."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid not in (0, owner_uid):
            raise PermissionError(f"token file {path} must be a private (0600) file you own")
        return fh.read(512).strip()


def build_bpf(uid: int | None, comms: list[str]) -> Any:
    """Compile and load the eBPF program with the scope filter. Requires bcc + root."""
    from bcc import BPF  # lazy: module stays importable without bcc

    cflags: list[str] = []
    if uid is not None:
        cflags.append(f"-DFILTER_UID={uid}")
    if comms:
        cflags.append("-DFILTER_COMMS=1")
    bpf = BPF(text=BPF_SOURCE.read_text(encoding="utf-8"), cflags=cflags)
    if comms:
        table = bpf["allowed_comms"]
        for comm in comms:
            key = table.Key()
            key.comm = comm.encode()[:15]
            table[key] = table.Leaf(1)
    return bpf


def read_histograms(bpf: Any) -> dict[str, dict[str, int]]:
    """Per-process syscall-category counts from the ``sys_hist`` map: {comm: {category: n}}."""
    out: dict[str, dict[str, int]] = {}
    for key, leaf in bpf["sys_hist"].items():
        comm = key.comm.decode("utf-8", "replace")
        cat = HIST_NAMES.get(int(key.cat), "other")
        out.setdefault(comm, {})[cat] = out.get(comm, {}).get(cat, 0) + int(leaf.value)
    return out


def _serve_client(
    conn: socket.socket,
    token: str,
    ring: RingBuffer,
    histograms: Callable[[], dict[str, dict[str, int]]] | None,
    stop: Callable[[], object] | None,
) -> None:
    """One handshake and command; see ``axiom.core.tracer_protocol``."""
    with conn.makefile("rb") as lines:
        cnonce = lines.readline(MAX_LINE).strip()
        if not cnonce:
            return
        snonce = secrets.token_hex(32).encode()
        conn.sendall(snonce + b" " + proof(token, b"tracer", cnonce, snonce) + b"\n")
        answer = lines.readline(MAX_LINE).split()
    if len(answer) != 2 or not hmac.compare_digest(
        answer[0], proof(token, b"client", cnonce, snonce, answer[1])
    ):
        return
    command = answer[1]
    reply: dict[str, Any]
    if command == b"events":
        reply = {"events": ring.snapshot()}
        if histograms is not None:
            reply["histograms"] = histograms()
    elif command == b"ping" or (command == b"stop" and stop is not None):
        reply = {"ok": True}
    else:
        return
    conn.sendall(json.dumps(reply).encode() + b"\n")
    if command == b"stop" and stop is not None:
        stop()


def start_server(
    host: str,
    port: int,
    ring: RingBuffer,
    token: str,
    histograms: Callable[[], dict[str, dict[str, int]]] | None = None,
    stop: Callable[[], object] | None = None,
) -> socket.socket:
    """Bind and serve authenticated clients in a daemon thread; returns the listening socket.

    The ``events`` reply is ``{"events": [...]}`` plus, when ``histograms`` is given, a
    ``"histograms"`` key. ``stop`` enables the authenticated ``stop`` command."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(8)

    def serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:  # socket closed
                return
            with conn:
                conn.settimeout(2.0)
                try:
                    _serve_client(conn, token, ring, histograms, stop)
                except (OSError, ValueError) as exc:
                    logger.warning("Client send failed: %s", exc)

    threading.Thread(target=serve, daemon=True).start()
    return srv


def run_tracer(host: str, port: int, uid: int | None, comms: list[str], token: str) -> None:
    """Main daemon loop: attach probes, stream perf events into the ring buffer."""
    ring = RingBuffer()
    bpf = build_bpf(uid, comms)

    def handle_event(cpu: int, data: Any, size: int) -> None:  # noqa: ARG001 - BCC signature
        event = bpf["events"].event(data)
        ring.push(
            {
                "event_type": ETYPE_NAMES.get(event.etype, "unknown"),
                "pid": event.pid,
                "tid": event.tid,
                "uid": event.uid,
                "timestamp_ns": event.ts_ns,
                "comm": event.comm.decode("utf-8", "replace"),
                "arg": event.arg.decode("utf-8", "replace"),
            }
        )

    bpf["events"].open_perf_buffer(handle_event, page_cnt=64)
    stopped = threading.Event()
    srv = start_server(host, port, ring, token, lambda: read_histograms(bpf), stopped.set)
    logger.info("Tracer running on %s:%d (uid=%s comms=%s).", host, port, uid, comms or "any")
    try:
        while not stopped.is_set():
            bpf.perf_buffer_poll(timeout=100)
    except KeyboardInterrupt:  # Ctrl-C or SIGTERM
        pass
    finally:
        logger.info("Shutting down tracer.")
        srv.shutdown(socket.SHUT_RDWR)  # wakes accept(); close() alone leaves it listening
        srv.close()


def main() -> None:
    """CLI entry point."""
    from axiom.core.config import get_settings

    s = get_settings()
    ap = argparse.ArgumentParser(description="AXIOM eBPF tracer daemon (Linux/WSL, root)")
    ap.add_argument("--host", default=s.ebpf_tracer_host)
    ap.add_argument("--port", type=int, default=s.ebpf_tracer_port)
    ap.add_argument("--uid", type=int, help="trace only this uid (default: $SUDO_UID)")
    ap.add_argument("--comm", action="append", default=[], help="trace only these process names")
    ap.add_argument("--allow-remote", action="store_true", help="permit a non-loopback --host")
    ap.add_argument("--all-users", action="store_true", help="trace every process on the host")
    ap.add_argument("--token-file", help="0600 file holding the token (else AXIOM_EBPF_TOKEN)")
    args = ap.parse_args()

    uid = args.uid
    if uid is None and not args.all_users and not args.comm:
        sudo_uid = os.environ.get("SUDO_UID")
        uid = int(sudo_uid) if sudo_uid and sudo_uid.isdigit() else None
        if uid is None:
            ap.error("no scope: pass --uid, --comm, or --all-users (or run via sudo)")
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        if not args.allow_remote:
            ap.error(f"refusing non-loopback --host {args.host} without --allow-remote")
        logger.warning("Binding %s exposes raw syscall events beyond loopback!", args.host)
    token = s.ebpf_token
    if args.token_file:
        sudo_uid = os.environ.get("SUDO_UID", "")
        try:
            token = read_token_file(
                args.token_file, int(sudo_uid) if sudo_uid.isdigit() else os.getuid()
            )
        except (OSError, UnicodeError) as exc:
            ap.exit(2, f"cannot use --token-file: {exc}\n")
    if not token:
        ap.exit(2, "AXIOM_EBPF_TOKEN is required: refusing to start an unauthenticated tracer\n")
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # clean shutdown
    try:
        scope = None if args.all_users else uid
        run_tracer(args.host, args.port, scope, args.comm, token)
    except ImportError:
        logger.error("bcc not installed. In WSL run: scripts/setup_ebpf_wsl.sh")
        raise
    except OSError as exc:
        logger.error("Tracer failed (need root? run with sudo): %s", exc)
        raise


if __name__ == "__main__":
    main()
