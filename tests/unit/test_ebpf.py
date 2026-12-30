"""eBPF tracer client + daemon socket tests using a real local TCP server (no BCC needed)."""

import asyncio
from types import SimpleNamespace

from axiom.services.ebpf_service import EbpfTracerClient
from axiom.workers.ebpf_worker import RingBuffer, start_server


def _client(port: int, enabled: bool = True) -> EbpfTracerClient:
    return EbpfTracerClient(
        SimpleNamespace(
            ebpf_enabled=enabled,
            ebpf_tracer_host="127.0.0.1",
            ebpf_tracer_port=port,
            tracer_token="",
        )
    )


def _ring() -> RingBuffer:
    r = RingBuffer(maxlen=3)
    for i, t in enumerate(["file_open", "net_connect", "file_open", "privilege"]):
        r.push(
            {"event_type": t, "pid": i, "tid": i, "timestamp_ns": i, "comm": "app", "arg": f"/f{i}"}
        )
    return r


async def test_summarize_via_worker_server():
    srv = start_server("127.0.0.1", 0, _ring())
    try:
        c = _client(srv.getsockname()[1])
        assert srv.getsockname()[0] == "127.0.0.1"
        assert await c.is_available() is True
        s = await c.summarize()
        assert s["app"]["syscall_count"] == 3  # ring dropped the oldest
        assert s["app"]["net_connect_count"] == 1 and s["app"]["priv_esc_count"] == 1
    finally:
        srv.close()


async def test_ring_buffer_snapshot_limit():
    r = _ring()
    assert [e["pid"] for e in r.snapshot(2)] == [2, 3]


async def test_unavailable_when_nothing_listening_and_cached():
    c = _client(1)
    assert await c.is_available() is False
    assert await c.fetch_events() == []
    # A server appearing is not noticed until the 5 s cache expires.
    srv = start_server("127.0.0.1", 0, _ring())
    try:
        c.settings.ebpf_tracer_port = srv.getsockname()[1]
        assert await c.is_available() is False
        c._avail = (0.0, False)
        assert await c.is_available() is True
    finally:
        srv.close()


async def test_disabled_never_connects():
    c = _client(1, enabled=False)
    assert await c.is_available() is False and await c.summarize() == {}


async def test_garbage_reply_degrades():
    async def handle(_r, w):
        w.write(b"not json\n")
        await w.drain()
        w.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        assert await _client(port).fetch_events() == []
    finally:
        server.close()
        await server.wait_closed()


async def test_large_reply_not_truncated_by_stream_limit():
    ring = RingBuffer()
    for i in range(1000):
        ring.push({"event_type": "file_open", "pid": i, "comm": "x", "arg": "p" * 200})
    srv = start_server("127.0.0.1", 0, ring)
    try:
        assert len(await _client(srv.getsockname()[1]).fetch_events()) == 1000
    finally:
        srv.close()


async def test_token_required_and_constant_time_check():
    srv = start_server("127.0.0.1", 0, _ring(), token="s3cret")
    port = srv.getsockname()[1]
    try:
        good = _client(port)
        good.settings.tracer_token = "s3cret"
        assert len(await good.fetch_events()) == 3
        bad = _client(port)
        bad.settings.tracer_token = "wrong"
        assert await bad.fetch_events() == []
        assert await _client(port).fetch_events(timeout=0.5) == []  # no token sent
    finally:
        srv.close()


def test_remote_host_refused_without_flag(monkeypatch):
    import pytest

    from axiom.workers import ebpf_worker

    monkeypatch.setattr("sys.argv", ["x", "--host", "0.0.0.0", "--uid", "1"])
    with pytest.raises(SystemExit):
        ebpf_worker.main()


def test_tracer_refuses_to_start_without_token(monkeypatch):
    import pytest

    from axiom.core.config import get_settings
    from axiom.workers import ebpf_worker

    monkeypatch.delenv("AXIOM_EBPF_TOKEN", raising=False)
    get_settings.cache_clear()
    monkeypatch.setattr("sys.argv", ["x", "--uid", "1"])
    monkeypatch.setattr(ebpf_worker, "run_tracer", lambda *a: pytest.fail("must not start"))
    with pytest.raises(SystemExit) as exc:
        ebpf_worker.main()
    assert exc.value.code != 0
    get_settings.cache_clear()


async def test_summarize_reports_paths_and_histograms():
    ring = RingBuffer()
    for p in ("/a", "/b", "/a"):
        ring.push({"event_type": "file_open", "comm": "app", "arg": p})
    srv = start_server("127.0.0.1", 0, ring, histograms=lambda: {"app": {"file": 3, "net": 1}})
    try:
        s = await _client(srv.getsockname()[1]).summarize()
    finally:
        srv.close()
    assert s["app"]["open_paths"] == ["/a", "/b"]
    assert s["app"]["syscall_hist"] == {"file": 3, "net": 1}


async def test_summarize_without_histograms_is_unchanged():
    srv = start_server("127.0.0.1", 0, _ring())
    try:
        s = await _client(srv.getsockname()[1]).summarize()
    finally:
        srv.close()
    assert "syscall_hist" not in s["app"]
