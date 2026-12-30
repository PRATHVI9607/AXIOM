"""`axiom trace`: token file handling and the sudo command line (nothing runs as root)."""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import stat
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom import cli
from axiom.core import tracer_protocol
from axiom.core.config import Settings, get_settings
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
    get_settings.cache_clear()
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
        srv.shutdown(socket.SHUT_RDWR)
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
        srv.shutdown(socket.SHUT_RDWR)
        srv.close()
    assert calls == []  # no sudo, no kill
    assert "tracer stopped" in capsys.readouterr().out


def test_stop_without_the_token_is_refused():
    stopped = threading.Event()
    srv = start_server("127.0.0.1", 0, RingBuffer(), "tok", stop=stopped.set)
    try:
        port = srv.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s, s.makefile("rb") as f:
            s.sendall(b"cnonce\n")
            f.readline()
            s.sendall(b"0" * 64 + b" stop\n")
            assert f.readline() == b""
        with pytest.raises(tracer_protocol.TracerAuthError):
            asyncio.run(tracer_protocol.request("127.0.0.1", port, "wrong", "stop"))
        assert not stopped.is_set()
    finally:
        srv.shutdown(socket.SHUT_RDWR)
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
