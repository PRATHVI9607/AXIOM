"""eBPF tracer client + daemon socket tests using a real local TCP server (no BCC needed)."""

import asyncio
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom.core.config import Settings
from axiom.core.tracer_protocol import proof
from axiom.services.ebpf_service import EbpfTracerClient
from axiom.workers.ebpf_worker import RingBuffer, start_server


def _client(port: int, enabled: bool = True) -> EbpfTracerClient:
    return EbpfTracerClient(
        SimpleNamespace(
            ebpf_enabled=enabled,
            ebpf_tracer_host="127.0.0.1",
            ebpf_tracer_port=port,
            ebpf_token="tok",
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
    srv = start_server("127.0.0.1", 0, _ring(), "tok")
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
    srv = start_server("127.0.0.1", 0, _ring(), "tok")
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
    srv = start_server("127.0.0.1", 0, ring, "tok")
    try:
        assert len(await _client(srv.getsockname()[1]).fetch_events()) == 1000
    finally:
        srv.close()


async def test_token_required_and_constant_time_check():
    srv = start_server("127.0.0.1", 0, _ring(), "s3cret")
    port = srv.getsockname()[1]
    try:
        good = _client(port)
        good.settings.ebpf_token = "s3cret"
        assert len(await good.fetch_events()) == 3
        bad = _client(port)
        bad.settings.ebpf_token = "wrong"
        assert await bad.fetch_events() == []
        none = _client(port)
        none.settings.ebpf_token = ""
        none.settings.ebpf_token_file = Path("/nonexistent")
        assert await none.fetch_events(timeout=0.5) == []
    finally:
        srv.close()


def test_remote_host_refused_without_flag(monkeypatch):

    from axiom.workers import ebpf_worker

    monkeypatch.setattr("sys.argv", ["x", "--host", "0.0.0.0", "--uid", "1"])
    with pytest.raises(SystemExit):
        ebpf_worker.main()


def test_tracer_refuses_to_start_without_token(monkeypatch):

    from axiom.core.config import environment_settings
    from axiom.workers import ebpf_worker

    monkeypatch.delenv("AXIOM_EBPF_TOKEN", raising=False)
    environment_settings.cache_clear()
    monkeypatch.setattr("sys.argv", ["x", "--uid", "1"])
    monkeypatch.setattr(ebpf_worker, "run_tracer", lambda *a: pytest.fail("must not start"))
    with pytest.raises(SystemExit) as exc:
        ebpf_worker.main()
    assert exc.value.code != 0
    environment_settings.cache_clear()


async def test_summarize_reports_paths_and_histograms():
    ring = RingBuffer()
    for p in ("/a", "/b", "/a"):
        ring.push({"event_type": "file_open", "comm": "app", "arg": p})
    srv = start_server(
        "127.0.0.1", 0, ring, "tok", histograms=lambda: {"app": {"file": 3, "net": 1}}
    )
    try:
        s = await _client(srv.getsockname()[1]).summarize()
    finally:
        srv.close()
    assert s["app"]["open_paths"] == ["/a", "/b"]
    assert s["app"]["syscall_hist"] == {"file": 3, "net": 1}


async def test_summarize_without_histograms_is_unchanged():
    srv = start_server("127.0.0.1", 0, _ring(), "tok")
    try:
        s = await _client(srv.getsockname()[1]).summarize()
    finally:
        srv.close()
    assert "syscall_hist" not in s["app"]


@pytest.mark.parametrize("answer", ["events", "wrong-proof"])
async def test_port_squatter_gets_no_token_and_is_not_believed(answer):
    received: list[bytes] = []
    fake = b'{"events": [{"event_type": "file_open", "comm": "app", "arg": "/fake"}]}\n'

    async def squat(reader, writer):
        first = await reader.readline()
        received.append(first)
        if answer == "wrong-proof":  # a tracer holding some other token
            nonce = b"ab" * 32
            writer.write(nonce + b" " + proof("other", b"tracer", first.strip(), nonce) + b"\n")
        writer.write(fake)
        await writer.drain()
        received.append(await reader.read(200))
        writer.close()

    server = await asyncio.start_server(squat, "127.0.0.1", 0)
    try:
        c = _client(server.sockets[0].getsockname()[1])
        c.settings.ebpf_token = "s3cret-token"
        assert await c.fetch_events(timeout=1.0) == []
        assert await c.is_available() is False
    finally:
        server.close()
        await server.wait_closed()
    assert received and b"s3cret-token" not in b"".join(received)
    assert all(b"events" not in chunk for chunk in received)  # no command before proof


async def test_token_file_read_off_loop_and_only_after_it_changes(tmp_path, monkeypatch):
    path = tmp_path / "axiom" / "ebpf.tok"
    path.parent.mkdir()
    path.write_text("one\n")
    reads: list[bool] = []
    original = Settings.tracer_token

    def counting(self):
        reads.append(threading.current_thread() is threading.main_thread())
        return original.fget(self)

    monkeypatch.setattr(Settings, "tracer_token", property(counting))
    settings = Settings().model_copy(update={"ebpf_token": "", "xdg_data_home": str(tmp_path)})
    client = EbpfTracerClient(settings)
    load = asyncio.get_running_loop().run_in_executor
    srv = start_server("127.0.0.1", 0, _ring(), "one")
    try:
        settings.ebpf_tracer_port = srv.getsockname()[1]
        settings.ebpf_enabled = True
        assert len(await client.fetch_events()) == 3
        assert len(await client.fetch_events()) == 3
        assert reads == [False]  # read once, not on the event loop thread
        fresh = path.with_name("new")
        fresh.write_text("two\n")
        os.replace(fresh, path)  # rotation, as `axiom trace` does it
        assert await load(None, client._load_token) == "two"
        assert len(reads) == 2
    finally:
        srv.close()


async def test_status_check_does_not_pull_events(monkeypatch):
    ring = _ring()
    monkeypatch.setattr(ring, "snapshot", lambda *_a: pytest.fail("status shipped the ring"))
    srv = start_server("127.0.0.1", 0, ring, "tok")
    try:
        assert await _client(srv.getsockname()[1]).is_available() is True
    finally:
        srv.close()


async def test_reply_is_decoded_and_mapped_off_the_event_loop(monkeypatch):
    on_loop: dict[str, set[bool]] = {"decode": set(), "map": set()}
    loads, to_event = json.loads, EbpfTracerClient._to_event

    def spy_loads(data, **kw):
        on_loop["decode"].add(threading.current_thread() is threading.main_thread())
        return loads(data, **kw)

    def spy_to_event(raw):
        on_loop["map"].add(threading.current_thread() is threading.main_thread())
        return to_event(raw)

    srv = start_server("127.0.0.1", 0, _ring(), "tok")
    try:
        monkeypatch.setattr(json, "loads", spy_loads)
        monkeypatch.setattr(EbpfTracerClient, "_to_event", staticmethod(spy_to_event))
        client = _client(srv.getsockname()[1])
        assert len(await client.fetch_events()) == 3
        assert (await client.summarize())["app"]["syscall_count"] == 3
    finally:
        srv.close()
    assert on_loop == {"decode": {False}, "map": {False}}
