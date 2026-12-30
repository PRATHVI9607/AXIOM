"""`axiom trace`: token file handling and the sudo command line (nothing runs as root)."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from axiom import cli
from axiom.core.config import Settings
from axiom.workers import ebpf_worker
from axiom.workers.ebpf_worker import read_token_file, write_pid_file


@pytest.fixture
def data_home(tmp_path, set_env, monkeypatch) -> Path:
    set_env(XDG_DATA_HOME=str(tmp_path), AXIOM_EBPF_TOKEN=None)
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
    assert cli.main(["trace"]) == 0 and calls[-2] == [token]  # reused
    assert Settings().tracer_token == token  # what `axiom serve` sends


def test_ctrl_c_waits_for_the_tracer_instead_of_killing_sudo(data_home, monkeypatch):
    calls = _fake_run(monkeypatch, interrupt=True)
    assert cli.main(["trace"]) == cli.EXIT_OK
    assert calls[-1] == ["waited 2"]


def test_env_token_wins_and_is_not_persisted(data_home, set_env, monkeypatch):
    set_env(AXIOM_EBPF_TOKEN="from-env")
    calls = _fake_run(monkeypatch)
    assert cli.main(["trace"]) == 0
    assert calls[1] == ["from-env"] and "from-env" not in " ".join(calls[0])
    assert not (data_home / "axiom" / "ebpf.tok").exists()


def test_file_token_is_not_sent_off_host(data_home, set_env):
    cli._create_token_file(data_home / "axiom" / "ebpf.tok")
    assert Settings().tracer_token
    set_env(AXIOM_EBPF_TRACER_HOST="203.0.113.5")
    assert Settings().tracer_token == ""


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


def test_stop_only_kills_a_real_tracer(data_home, monkeypatch, capsys):
    calls = _fake_run(monkeypatch)
    pid_file = data_home / "axiom" / "ebpf.pid"
    pid_file.parent.mkdir()
    write_pid_file(pid_file)  # our own pid: alive, but not the tracer
    assert cli.main(["trace", "--stop"]) == 0 and calls == []
    assert "not running" in capsys.readouterr().out
    monkeypatch.setattr(cli, "_tracer_pid", lambda _p: 4242)
    assert cli.main(["trace", "--stop"]) == 0 and calls == [["/usr/bin/sudo", "kill", "4242"]]
    assert cli.main(["trace"]) == 0 and len(calls) == 1  # already running


def test_worker_takes_the_token_file_and_removes_its_pid_file(tmp_path, monkeypatch, set_env):
    set_env(AXIOM_EBPF_TOKEN=None)
    tok, pid_file = tmp_path / "t", tmp_path / "p"
    tok.write_text("abc\n")
    tok.chmod(0o600)
    seen: list[str] = []

    class Bpf(dict):
        def __getitem__(self, _key):
            return SimpleNamespace(open_perf_buffer=lambda *a, **k: None)

        def perf_buffer_poll(self, timeout):
            seen.append(pid_file.read_text().strip())
            raise KeyboardInterrupt  # what SIGTERM from `--stop` raises

    def start(_host, _port, _ring, token, _hist):
        seen.append(token)

    monkeypatch.setattr(ebpf_worker, "build_bpf", lambda *_a: Bpf())
    monkeypatch.setattr(ebpf_worker, "start_server", start)
    monkeypatch.setattr(ebpf_worker.signal, "signal", lambda *_a: None)
    argv = ["x", "--uid", "1", "--token-file", str(tok), "--pid-file", str(pid_file)]
    monkeypatch.setattr("sys.argv", argv)
    ebpf_worker.main()
    assert seen == ["abc", str(os.getpid())] and not pid_file.exists()
    tok.chmod(0o644)
    with pytest.raises(SystemExit) as exc:
        ebpf_worker.main()
    assert exc.value.code == 2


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
