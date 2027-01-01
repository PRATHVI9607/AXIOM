"""`axiom trace`: token file handling and the sudo command line (nothing runs as root)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom import cli
from axiom.core import tracer_protocol
from axiom.core.config import Settings, environment_settings
from axiom.workers import ebpf_worker
from axiom.workers.ebpf_worker import RingBuffer, read_token_file, start_server


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def data_home(tmp_path, set_env, monkeypatch) -> Path:
    port = str(_free_port())  # a real tracer may own the default port on this machine
    set_env(XDG_DATA_HOME=str(tmp_path), AXIOM_EBPF_TOKEN=None, AXIOM_EBPF_TRACER_PORT=port)
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.setattr(cli.shutil, "which", lambda _n: "/usr/bin/sudo")
    bcc = tmp_path / "sys" / "bcc"
    bcc.mkdir(parents=True)
    monkeypatch.setattr(cli, "_find_bcc", lambda: bcc)
    return tmp_path


def _fake_run(monkeypatch, code: int = 0, interrupt: bool = False) -> list[list[str]]:
    """Fake both ways of running a command; `calls` records argv, token and waits."""
    calls: list[list[str]] = []

    def run(cmd, **kw):
        calls.append(cmd)
        if "--token-file" in cmd:
            path = Path(cmd[cmd.index("--token-file") + 1])
            calls.append([read_token_file(str(path), os.getuid())])
            shim = Path(cmd[2].removeprefix("PYTHONPATH=").split(os.pathsep)[0])
            assert [p.name for p in shim.iterdir()] == ["bcc"] and kw["cwd"] == "/"
        return SimpleNamespace(returncode=code)

    class Proc:
        def __init__(self, cmd, **kw):
            run(cmd, **kw)
            self.waits = 0

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def wait(self):
            self.waits += 1
            if interrupt and self.waits == 1:
                raise KeyboardInterrupt
            calls.append([f"waited {self.waits}"])
            return code

        def kill(self):
            raise AssertionError("never kill sudo")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", Proc)
    return calls


def test_trace_builds_private_token_and_loopback_command(data_home, monkeypatch):
    calls = _fake_run(monkeypatch)
    assert cli.main(["trace", "--comm", "node", "--comm", "app"]) == 0
    cmd, [token], _ = calls
    assert cmd[cmd.index("-m") - 1] == "-P"  # root must not import from the caller's directory
    tok = data_home / "axiom" / "ebpf.tok"
    assert stat.S_IMODE(tok.stat().st_mode) == 0o600
    assert token == tok.read_text().strip() and len(token) == 64
    assert token not in " ".join(cmd)
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--uid") + 1] == str(os.getuid())
    assert cmd[-4:] == ["--comm", "node", "--comm", "app"]
    assert Settings().tracer_token == token  # what `axiom serve` uses


def test_every_start_rotates_the_token(data_home, monkeypatch):
    calls = _fake_run(monkeypatch)
    assert cli.main(["trace"]) == 0
    first = calls[1]
    assert cli.main(["trace"]) == 0
    assert calls[-2] != first
    assert stat.S_IMODE((data_home / "axiom" / "ebpf.tok").stat().st_mode) == 0o600


def test_hostile_dotenv_cannot_pick_token_or_port(data_home, tmp_path, set_env, monkeypatch):
    set_env(AXIOM_EBPF_TRACER_PORT=None)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text(
        "AXIOM_EBPF_TOKEN=attacker\nAXIOM_EBPF_TRACER_PORT=8799\n"
        "AXIOM_EBPF_TRACER_HOST=203.0.113.5\nXDG_DATA_HOME=/tmp/evil\n"
    )
    monkeypatch.chdir(repo)
    environment_settings.cache_clear()
    s = Settings()
    assert (s.ebpf_token, s.ebpf_tracer_port, s.ebpf_tracer_host) == ("", 8770, "127.0.0.1")
    monkeypatch.setattr(cli, "_ask_tracer", lambda *_a: "down")
    monkeypatch.setattr(cli, "_port_free", lambda _p: True)
    calls = _fake_run(monkeypatch)
    assert cli.main(["trace"]) == 0
    cmd, [token], _ = calls
    assert token != "attacker" and len(token) == 64
    assert cmd[cmd.index("--port") + 1] == "8770"


def test_start_leaves_a_foreign_listener_and_the_token_alone(data_home, monkeypatch, capsys):
    calls = _fake_run(monkeypatch)
    tok = data_home / "axiom" / "ebpf.tok"
    cli._write_token(tok, "old")
    srv = start_server("127.0.0.1", Settings().ebpf_tracer_port, RingBuffer(), "someone-else")
    try:
        assert cli.main(["trace"]) == cli.EXIT_ERROR
        assert cli.main(["trace", "--stop"]) == cli.EXIT_ERROR
    finally:
        srv.close()
    assert calls == [] and tok.read_text() == "old\n"
    assert "does not prove" in capsys.readouterr().err


def test_concurrent_start_does_not_rotate(data_home, monkeypatch, capsys):
    import fcntl

    calls = _fake_run(monkeypatch)
    tok = data_home / "axiom" / "ebpf.tok"
    cli._write_token(tok, "old")
    with open(tok.with_name("ebpf.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert cli.main(["trace"]) == cli.EXIT_ERROR
    assert calls == [] and tok.read_text() == "old\n"
    assert "another" in capsys.readouterr().err


def test_stop_goes_over_the_authenticated_socket(data_home, monkeypatch, capsys):
    calls = _fake_run(monkeypatch)
    assert cli.main(["trace", "--stop"]) == 0
    assert "not running" in capsys.readouterr().out
    cli._write_token(data_home / "axiom" / "ebpf.tok", "tok")
    stopped = threading.Event()
    port = Settings().ebpf_tracer_port
    srv = start_server("127.0.0.1", port, RingBuffer(), "tok", stop=stopped.set)
    try:
        assert cli.main(["trace"]) == 0  # already running
        assert not stopped.is_set()
        assert cli.main(["trace", "--stop"]) == 0 and stopped.wait(2)
    finally:
        srv.close()
    assert calls == []  # no sudo, no kill
    assert "tracer stopped" in capsys.readouterr().out


def test_stop_without_the_token_is_refused():
    stopped = threading.Event()
    srv = start_server("127.0.0.1", 0, RingBuffer(), "tok", stop=stopped.set)
    try:
        port = srv.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s, s.makefile("rb") as f:
            s.sendall(b"c" * 64 + b"\n")
            f.readline()
            s.sendall(b"0" * 64 + b" stop\n")
            assert f.readline() == b""
        with pytest.raises(tracer_protocol.TracerAuthError):
            asyncio.run(tracer_protocol.request("127.0.0.1", port, "wrong", "stop"))
        assert not stopped.is_set()
    finally:
        srv.close()


def test_newest_system_bcc_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda _n: None)
    for py in ("python3.9", "python3.13"):
        pkg = tmp_path / py / "site-packages" / "bcc"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").touch()
    assert cli._find_bcc(tmp_path).parts[-3] == "python3.13"


def test_ctrl_c_waits_for_the_tracer_instead_of_killing_sudo(data_home, monkeypatch):
    calls = _fake_run(monkeypatch, interrupt=True)
    assert cli.main(["trace"]) == cli.EXIT_OK
    assert calls[-1] == ["waited 2"]


def test_help_states_the_trust_assumption(capsys):
    with pytest.raises(SystemExit):
        cli.main(["trace", "--help"])
    assert "Trust assumption" in capsys.readouterr().out


def test_env_token_wins_and_is_not_persisted(data_home, set_env, monkeypatch):
    set_env(AXIOM_EBPF_TOKEN="from-env")
    calls = _fake_run(monkeypatch)
    assert cli.main(["trace"]) == 0
    assert calls[1] == ["from-env"] and "from-env" not in " ".join(calls[0])
    assert not (data_home / "axiom" / "ebpf.tok").exists()


@pytest.mark.parametrize("missing", ["bcc", "sudo"])
def test_missing_prerequisite_is_a_message(data_home, monkeypatch, capsys, missing):
    if missing == "bcc":
        monkeypatch.setattr(cli, "_find_bcc", lambda: None)
    else:
        monkeypatch.setattr(cli.shutil, "which", lambda _n: None)
    assert cli.main(["trace"]) == cli.EXIT_ERROR
    assert missing in capsys.readouterr().err


def test_refuses_under_sudo_and_reports_failure(data_home, monkeypatch, capsys):
    _fake_run(monkeypatch, code=1)
    assert cli.main(["trace"]) == cli.EXIT_ERROR
    monkeypatch.setenv("SUDO_UID", "1000")
    assert cli.main(["trace"]) == cli.EXIT_ERROR
    assert "without sudo" in capsys.readouterr().err


def _run_worker(tmp_path, monkeypatch, set_env, poll) -> int:
    """`ebpf_worker.main()` with a fake BPF object; returns the port it served on."""
    set_env(AXIOM_EBPF_TOKEN=None)
    tok = tmp_path / "t"
    tok.write_text("abc\n")
    tok.chmod(0o600)
    port = _free_port()

    class Bpf(dict):
        def __getitem__(self, _key):
            return SimpleNamespace(open_perf_buffer=lambda *a, **k: None, items=lambda: [])

        def perf_buffer_poll(self, timeout):
            poll(port)

    monkeypatch.setattr(ebpf_worker, "build_bpf", lambda *_a: Bpf())
    argv = ["x", "--uid", "1", "--port", str(port), "--token-file", str(tok)]
    monkeypatch.setattr("sys.argv", argv)
    old = signal.getsignal(signal.SIGTERM)
    try:
        ebpf_worker.main()
    finally:
        signal.signal(signal.SIGTERM, old)
    return port


def _assert_closed(port: int) -> None:
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection(("127.0.0.1", port), timeout=2)


def test_worker_shuts_down_cleanly_on_sigterm(tmp_path, monkeypatch, set_env):
    def poll(_port):
        os.kill(os.getpid(), signal.SIGTERM)

    _assert_closed(_run_worker(tmp_path, monkeypatch, set_env, poll))


def test_worker_exits_on_the_stop_command(tmp_path, monkeypatch, set_env):
    polls: list[int] = []

    def poll(port):
        polls.append(port)
        assert len(polls) < 3, "stop was ignored"
        asyncio.run(tracer_protocol.request("127.0.0.1", port, "abc", "stop"))

    _assert_closed(_run_worker(tmp_path, monkeypatch, set_env, poll))


def test_token_file_must_be_private_and_not_a_symlink(tmp_path):
    tok = tmp_path / "t"
    tok.write_text("abc\n")
    tok.chmod(0o644)
    with pytest.raises(PermissionError):
        read_token_file(str(tok), os.getuid())
    tok.chmod(0o600)
    assert read_token_file(str(tok), os.getuid()) == "abc"
    link = tmp_path / "l"
    link.symlink_to(tok)
    with pytest.raises(OSError):
        read_token_file(str(link), os.getuid())


def _raw(port: int, cnonce: bytes, answer) -> tuple[bytes, bytes, bytes]:
    """Speak the protocol by hand; returns (tracer nonce, tracer proof, reply line)."""
    with socket.create_connection(("127.0.0.1", port), timeout=2) as s, s.makefile("rb") as f:
        s.sendall(cnonce + b"\n")
        snonce, tracer_proof = f.readline().split()
        s.sendall(answer(cnonce, snonce, tracer_proof) + b"\n")
        return snonce, tracer_proof, f.readline()


@pytest.fixture
def server():
    stopped = threading.Event()
    srv = start_server("127.0.0.1", 0, RingBuffer(), "tok", stop=stopped.set)
    yield srv.getsockname()[1], stopped
    srv.close()


def _ask(port: int, command: str) -> dict:
    data = asyncio.run(tracer_protocol.request("127.0.0.1", port, "tok", command))
    return tracer_protocol.decode_reply(data)


def test_reflected_tampered_and_replayed_proofs_are_rejected(server):
    port, stopped = server
    nonce = b"a" * 64
    mac = tracer_protocol.proof

    def valid(command, snonce=None):
        def answer(c, sn, _pr):
            return mac("tok", b"client", c, snonce or sn, command) + b" " + command

        return answer

    assert _raw(port, nonce, lambda _c, _sn, pr: pr + b" stop")[2] == b""  # reflection
    tampered = _raw(port, nonce, lambda c, sn, _p: mac("tok", b"client", c, sn, b"ping") + b" stop")
    assert tampered[2] == b""
    first_nonce, _, reply = _raw(port, nonce, valid(b"ping"))
    assert reply == b'{"ok": true}\n'
    assert _raw(port, nonce, valid(b"stop", first_nonce))[2] == b""  # replay
    assert not stopped.is_set()


@pytest.mark.parametrize("command", ["ping", "stop"])
def test_trickling_client_does_not_delay_others(server, command):
    port, _ = server
    with socket.create_connection(("127.0.0.1", port)) as slow:
        slow.send(b"a")
        start = time.monotonic()
        assert _ask(port, command) == {"ok": True}
        assert time.monotonic() - start < 1.0


def test_client_deadline_is_total_not_per_read(server, monkeypatch):
    monkeypatch.setattr(ebpf_worker, "CLIENT_DEADLINE_S", 0.4)
    with socket.create_connection(("127.0.0.1", server[0]), timeout=2) as slow:
        start = time.monotonic()
        with pytest.raises(OSError):  # reset/broken pipe once the tracer hangs up
            while time.monotonic() - start < 2:
                slow.send(b"a")
                time.sleep(0.1)
        assert time.monotonic() - start < 1.0


@pytest.mark.parametrize("command", ["ping", "stop"])
def test_flood_of_trickling_clients_cannot_shut_out_the_token_holder(server, command):
    port, _ = server
    held = [socket.create_connection(("127.0.0.1", port), timeout=2) for _ in range(64)]
    try:
        for s in held:
            s.send(b"a")
        start = time.monotonic()
        assert _ask(port, command) == {"ok": True}
        assert time.monotonic() - start < 1.0
        # the oldest made room; TCP says so with a reset if its byte was still unread, else with EOF
        try:
            assert held[0].recv(1) == b""
        except ConnectionResetError:
            pass
    finally:
        for s in held:
            s.close()


def test_authenticated_connections_are_never_evicted(monkeypatch):
    monkeypatch.setattr(ebpf_worker, "MAX_CLIENTS", 1)
    ring = RingBuffer()
    for _ in range(1000):
        ring.push({"arg": "p" * 8000})  # a reply too big to fit in the socket buffers
    srv = start_server("127.0.0.1", 0, ring, "tok")
    port = srv.getsockname()[1]
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s, s.makefile("rb") as f:
            nonce = b"a" * 64
            s.sendall(nonce + b"\n")
            snonce = f.readline().split()[0]
            mac = tracer_protocol.proof("tok", b"client", nonce, snonce, b"events")
            s.sendall(mac + b" events\n")
            first = f.read(1)  # the reply has started, so the tracer accepted the proof
            assert cli._ask_tracer(port, "tok", "ping") == "silent"
            assert len(json.loads(first + f.readline())["events"]) == 1000
    finally:
        srv.close()


@pytest.mark.parametrize("cnonce", [b"x", b"A" * 64, b"a" * 63, b"a" * 30 + b"\0" + b"a" * 33])
def test_tracer_rejects_malformed_client_nonce(server, cnonce):
    with socket.create_connection(("127.0.0.1", server[0]), timeout=2) as s:
        s.sendall(cnonce + b"\n")
        assert s.recv(200) == b""


@pytest.mark.parametrize(
    "snonce,padding", [(b"x", 0), (b"a" * 30 + b"\0" + b"a" * 33, 0), (b"a" * 64, 100_000)]
)
async def test_client_rejects_malformed_or_oversized_hello(snonce, padding):
    async def handle(reader, writer):
        cnonce = (await reader.readline()).strip()
        mac = tracer_protocol.proof("tok", b"tracer", cnonce, snonce)
        writer.write(snonce + b" " * (padding + 1) + mac + b"\n")
        await reader.readline()
        writer.write(b'{"ok": true}\n')
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        port = srv.sockets[0].getsockname()[1]
        with pytest.raises(ValueError):
            await tracer_protocol.request("127.0.0.1", port, "tok", "ping")
    finally:
        srv.close()


@pytest.mark.parametrize("argv", [["trace"], ["trace", "--stop"]])
def test_hung_listener_is_reported_as_not_responding(data_home, monkeypatch, capsys, argv):
    calls = _fake_run(monkeypatch)
    cli._write_token(data_home / "axiom" / "ebpf.tok", "tok")
    with socket.socket() as hung:  # accepts into its backlog, never answers
        hung.bind(("127.0.0.1", Settings().ebpf_tracer_port))
        hung.listen()
        assert cli.main(argv) == cli.EXIT_ERROR
    assert "not responding" in capsys.readouterr().err and calls == []


@pytest.mark.parametrize("partial", [b"", b'{"ok"'])
def test_connection_cut_after_authentication_is_not_called_foreign(partial):
    def serve(listener):
        conn, _ = listener.accept()
        with conn, conn.makefile("rb") as lines:
            cnonce = lines.readline().strip()
            nonce = b"a" * 64
            mac = tracer_protocol.proof("tok", b"tracer", cnonce, nonce)
            conn.sendall(nonce + b" " + mac + b"\n")
            lines.readline()
            conn.sendall(partial)

    with socket.create_server(("127.0.0.1", 0)) as listener:
        thread = threading.Thread(target=serve, args=(listener,), daemon=True)
        thread.start()
        assert cli._ask_tracer(listener.getsockname()[1], "tok", "stop") == "silent"
        thread.join(2)


def _fake_bcc(monkeypatch) -> list[SimpleNamespace]:
    """A `bcc` module whose BPF records how it was compiled and what its maps hold."""
    built: list[SimpleNamespace] = []

    class Table(dict):
        Key, Leaf = SimpleNamespace, staticmethod(lambda n: n)

        def __setitem__(self, key, leaf):
            super().__setitem__(key.comm, leaf)

    class BPF(SimpleNamespace):
        def __init__(self, text, cflags):
            super().__init__(text=text, cflags=cflags, tables={"allowed_comms": Table()})
            built.append(self)

        def __getitem__(self, name):
            return self.tables[name]

    monkeypatch.setitem(sys.modules, "bcc", SimpleNamespace(BPF=BPF))
    return built


def test_probe_is_compiled_with_the_requested_scope(monkeypatch):
    built = _fake_bcc(monkeypatch)
    ebpf_worker.build_bpf(1000, [])
    ebpf_worker.build_bpf(None, ["python", "a-very-long-process-name"])
    assert built[0].cflags == ["-DFILTER_UID=1000"] and "sys_hist" in built[0].text
    assert built[1].cflags == ["-DFILTER_COMMS=1"]
    # the kernel keeps 15 bytes of a process name
    assert dict(built[1]["allowed_comms"]) == {b"python": 1, b"a-very-long-pro": 1}


def test_histograms_add_up_per_process_and_category():
    names = {v: k for k, v in ebpf_worker.HIST_NAMES.items()}
    rows = [
        (SimpleNamespace(comm=b"py", cat=names["file"]), SimpleNamespace(value=2)),
        (SimpleNamespace(comm=b"py", cat=names["net"]), SimpleNamespace(value=3)),
        (SimpleNamespace(comm=b"\xff", cat=999), SimpleNamespace(value=1)),
        (SimpleNamespace(comm=b"\xff", cat=998), SimpleNamespace(value=4)),
    ]
    got = ebpf_worker.read_histograms({"sys_hist": dict_items(rows)})
    assert got == {"py": {"file": 2, "net": 3}, "\ufffd": {"other": 5}}


def dict_items(rows):
    return SimpleNamespace(items=lambda: rows)


def test_kernel_events_reach_the_client_decoded(monkeypatch):
    """perf buffer -> ring -> authenticated reply, with a fake perf buffer."""
    port, got = _free_port(), []
    etype, name = next(iter(ebpf_worker.ETYPE_NAMES.items()))
    raw = SimpleNamespace(
        etype=etype, pid=1, tid=2, uid=3, ts_ns=4, comm=b"py", arg=b"/etc/\xff"
    )  # fmt: skip

    class Bpf:
        def __getitem__(self, table):
            if table == "sys_hist":
                return dict_items([])
            return SimpleNamespace(
                event=lambda data: data,
                open_perf_buffer=lambda cb, page_cnt: setattr(self, "cb", cb),
            )

        def perf_buffer_poll(self, timeout):
            self.cb(0, raw, 0)
            got.append(asyncio.run(tracer_protocol.request("127.0.0.1", port, "abc", "events")))
            raise KeyboardInterrupt

    monkeypatch.setattr(ebpf_worker, "build_bpf", lambda *_a: Bpf())
    ebpf_worker.run_tracer("127.0.0.1", port, 1, [], "abc")
    assert json.loads(got[0])["events"] == [
        {"event_type": name, "pid": 1, "tid": 2, "uid": 3, "timestamp_ns": 4,
         "comm": "py", "arg": "/etc/\ufffd"}
    ]  # fmt: skip
    _assert_closed(port)


@pytest.mark.parametrize(
    ("argv", "env", "scope"),
    [
        (["--uid", "7"], {}, (7, [])),
        ([], {"SUDO_UID": "1000"}, (1000, [])),
        (["--comm", "py"], {"SUDO_UID": "1000"}, (None, ["py"])),
        (["--all-users", "--uid", "7"], {}, (None, [])),
        ([], {"SUDO_UID": "junk"}, None),
        ([], {}, None),
        (["--uid", "7", "--host", "10.0.0.1", "--allow-remote"], {}, (7, [])),
    ],
)
def test_tracer_scope_is_always_explicit(monkeypatch, set_env, argv, env, scope):
    set_env(AXIOM_EBPF_TOKEN="abc", SUDO_UID=env.get("SUDO_UID"))
    started = []
    monkeypatch.setattr(
        ebpf_worker, "run_tracer", lambda h, p, uid, comms, t: started.append((uid, comms))
    )
    monkeypatch.setattr("sys.argv", ["x", *argv])
    old = signal.getsignal(signal.SIGTERM)
    try:
        if scope is None:
            with pytest.raises(SystemExit):
                ebpf_worker.main()
        else:
            ebpf_worker.main()
    finally:
        signal.signal(signal.SIGTERM, old)
    assert started == ([] if scope is None else [scope])


def test_missing_bcc_or_root_is_reported_and_raised(monkeypatch, set_env, caplog):
    set_env(AXIOM_EBPF_TOKEN="abc")
    monkeypatch.setattr("sys.argv", ["x", "--uid", "1"])
    old = signal.getsignal(signal.SIGTERM)
    try:
        for exc, hint in ((ImportError("bcc"), "setup_ebpf"), (PermissionError("bpf"), "sudo")):

            def fail(*_a, exc=exc):
                raise exc

            monkeypatch.setattr(ebpf_worker, "build_bpf", fail)
            with pytest.raises(type(exc)):
                ebpf_worker.main()
            assert hint in caplog.text
    finally:
        signal.signal(signal.SIGTERM, old)
