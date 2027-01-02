"""AXIOM command-line entry point (installed as `axiom`).

axiom serve [--host H] [--port P]   migrate the DB, then start the backend
axiom migrate                       apply database migrations and exit
axiom user add --email E | list     manage password logins (`/auth/local`)
axiom check [PATH] [--base REF]     offline risk gate for CI / pre-commit (no server, no DB)
axiom analyze PATH                  like check, but never fails the build
axiom insights|deadcode|impact      dead code, cycles, hotspots, duplicates; tests for a change
axiom search QUERY [--path P] [-k N]  find functions by description (no server, no DB)
axiom trace [--comm C] [--stop]     start the eBPF tracer (separate root process, via sudo)
axiom version
"""

from __future__ import annotations

import argparse
import asyncio
import bisect
import fnmatch
import functools
import getpass
import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from collections import Counter, deque
from collections.abc import Callable, Coroutine, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from axiom import __version__

if TYPE_CHECKING:
    from alembic.config import Config

    from axiom.services.ast_service import Binding, ParsedFunction

logger = logging.getLogger("axiom.cli")

EXIT_OK, EXIT_GATE, EXIT_ERROR = 0, 1, 2


# --------------------------------------------------------------------------- migrations
def _alembic_config() -> Config:
    """Alembic configuration for the packaged migrations and the configured database."""
    from alembic.config import Config

    from axiom.core.config import get_settings

    script_dir = Path(__file__).resolve().parent / "migrations"
    if not (script_dir / "env.py").exists():
        raise RuntimeError(f"Migration scripts not found at {script_dir}; broken installation.")
    cfg = Config()
    cfg.set_main_option("script_location", str(script_dir))
    cfg.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
    return cfg


def run_migrations() -> None:
    """Upgrade the database to head using the migrations packaged inside `axiom/`.

    Raises RuntimeError with an actionable message on failure — there is deliberately no
    create_all fallback, so a broken schema never goes unnoticed.
    """
    from alembic import command

    from axiom.core.config import warn_ignored_dotenv

    warn_ignored_dotenv()  # a dropped DATABASE_URL would otherwise migrate the wrong database
    cfg = _alembic_config()
    try:
        command.upgrade(cfg, "head")
    except Exception as exc:  # alembic/SQLAlchemy/driver errors are all fatal here
        raise RuntimeError(
            f"Database migration failed: {exc}\n"
            "Check DATABASE_URL and that the database is reachable, then retry `axiom migrate`."
        ) from exc


def cmd_migrate(_args: argparse.Namespace) -> int:
    """Apply database migrations."""
    try:
        run_migrations()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print("Database is up to date.")
    return EXIT_OK


# --------------------------------------------------------------------------- user
MIN_PASSWORD_LENGTH = 12


def _read_password(from_stdin: bool) -> str:
    """A new password from stdin or a confirmed prompt, never argv or env; ValueError if bad."""
    if from_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        try:
            password = getpass.getpass("Password: ")
            if getpass.getpass("Repeat password: ") != password:
                raise ValueError("passwords do not match")
        except (EOFError, KeyboardInterrupt) as exc:
            raise ValueError("no password entered") from exc
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    return password


async def _user_add(args: argparse.Namespace, email: str, password_hash: str) -> None:
    """Create the user, or replace their hash with --reset-password; ValueError if refused."""
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from axiom.core.database import AsyncSessionLocal
    from axiom.models.db_models import User

    async with AsyncSessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email))
        if args.reset_password:
            if user is None:
                raise ValueError(f"no user with email {email}")
            user.password_hash = password_hash
        elif user is not None:
            raise ValueError(f"a user with email {user.email} already exists (--reset-password?)")
        else:
            db.add(
                User(
                    email=email,
                    username=args.username or email.partition("@")[0],
                    role=args.role or "developer",
                    password_hash=password_hash,
                )
            )
        try:
            await db.commit()
        except IntegrityError as exc:  # lost a creation race; str(exc) would print the hash
            raise ValueError(f"a user with email {email} already exists") from exc


async def _user_list() -> None:
    """Print one line per user."""
    from sqlalchemy import select

    from axiom.core.database import AsyncSessionLocal
    from axiom.models.db_models import User

    async with AsyncSessionLocal() as db:
        for user in await db.scalars(select(User).order_by(User.email)):
            login = "password" if user.password_hash else "no password"
            print(f"{user.email}\t{user.username}\t{user.role}\t{login}")


def cmd_user(args: argparse.Namespace) -> int:
    """`axiom user add|list` on the configured database (migrated first)."""
    from sqlalchemy.exc import SQLAlchemyError

    from axiom.core.database import engine
    from axiom.core.security import hash_password
    from axiom.models.db_models import canonical_email

    async def run(work: Coroutine[Any, Any, None]) -> None:
        try:
            await work
        finally:
            await engine.dispose()

    try:
        if args.user_command == "list":
            run_migrations()
            asyncio.run(run(_user_list()))
            return EXIT_OK
        email = canonical_email(args.email)
        if "@" not in email:
            raise ValueError(f"not an email address: {email!r}")
        if args.reset_password and (args.username or args.role):
            raise ValueError("--reset-password changes only the password")
        password = _read_password(args.password_stdin)
        run_migrations()
        asyncio.run(run(_user_add(args, email, hash_password(password))))
    except (RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except SQLAlchemyError as exc:  # `orig` is the driver message, without the bound hash
        print(f"error: database: {getattr(exc, 'orig', type(exc).__name__)}", file=sys.stderr)
        return EXIT_ERROR
    print(f"{'Password changed for' if args.reset_password else 'Created user'} {email}")
    return EXIT_OK


_GUESSED_HELP = "Also follow guessed call edges (unknown receivers, several candidates)"


def _add_scan_flags(p: argparse.ArgumentParser) -> None:
    """--jobs / --no-cache for the commands that scan a whole tree."""
    p.add_argument(
        "--jobs",
        type=int,
        default=min(os.cpu_count() or 1, 8),
        help="Worker processes (1 = serial)",
    )
    p.add_argument("--no-cache", action="store_true", help="Ignore and do not write the scan cache")


def cmd_serve(args: argparse.Namespace) -> int:
    """Validate configuration, migrate, and start the FastAPI backend with uvicorn."""
    import uvicorn

    from axiom.core.config import configure_logging, get_settings
    from axiom.core.security import validate_startup

    settings = get_settings()
    host = args.host or settings.host
    port = args.port or settings.port
    try:
        validate_startup(settings, host)
        run_migrations()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    configure_logging(settings.log_level, force=True)  # over main()'s warnings-only setup
    print(f"AXIOM {__version__} serving on http://{host}:{port}  (docs at /docs)")
    uvicorn.run(
        "axiom.main:app",
        host=host,
        port=port,
        log_level=args.log_level,
        reload=args.reload,
    )
    return EXIT_OK


# --------------------------------------------------------------------------- trace
TRACER_MODULE = "axiom.workers.ebpf_worker"


def _find_bcc(lib: Path = Path("/usr/lib")) -> Path | None:
    """The `bcc` package directory: importable here, else the newest system Python's."""
    spec = importlib.util.find_spec("bcc")
    if spec and spec.origin:
        return Path(spec.origin).parent

    def version(found: Path) -> tuple[int, ...]:
        return tuple(int(n) for n in re.findall(r"\d+", found.parts[-3]))  # python3.13

    for pattern in ("python3*/site-packages/bcc", "python3*/dist-packages/bcc"):
        for found in sorted(lib.glob(pattern), key=version, reverse=True):
            if (found / "__init__.py").is_file():
                return found
    return None


def _write_token(path: Path, token: str) -> None:
    """Atomically replace ``path`` with a 0600 file holding ``token``."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        fh.write(token + "\n")
    os.replace(tmp, path)


def _ask_tracer(port: int, token: str, command: str) -> str:
    """Send a command to the local tracer.

    "ok", "down" (nothing listens), "silent" (no answer in time) or "foreign" (wrong token).
    """
    from axiom.core import tracer_protocol

    if not token:  # nothing to authenticate with (never started): only the port can tell
        return "down" if _port_free(port) else "foreign"
    try:
        asyncio.run(tracer_protocol.request("127.0.0.1", port, token, command))
    except ConnectionRefusedError:
        return "down"
    except (TimeoutError, ConnectionResetError):  # hung, or at its connection cap
        return "silent"
    except (OSError, ValueError):
        return "foreign"
    return "ok"


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # same as the tracer
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def cmd_trace(args: argparse.Namespace) -> int:
    """Start (or `--stop`) the privileged eBPF tracer as a separate process through sudo."""
    from axiom.core.config import get_settings

    def fail(message: str) -> int:
        print(f"error: {message}", file=sys.stderr)
        return EXIT_ERROR

    if not sys.platform.startswith("linux"):
        return fail("the tracer needs Linux (or WSL2); AXIOM keeps working in static-only mode")
    if os.environ.get("SUDO_UID"):
        return fail("run `axiom trace` without sudo; it asks for sudo itself")
    import fcntl  # not on Windows

    settings = get_settings()
    port = settings.ebpf_tracer_port
    token_file = settings.ebpf_token_file
    state = _ask_tracer(port, settings.tracer_token, "stop" if args.stop else "ping")
    foreign = (
        f"something on port {port} does not prove it holds the tracer token; "
        "find it with `ss -ltnp` (it was not touched)"
    )
    if state == "silent":
        return fail(
            f"tracer not responding on port {port}; try again, or find the process with `ss -ltnp`"
        )
    if args.stop:
        if state == "foreign":
            return fail(foreign)
        print("tracer stopped" if state == "ok" else "tracer is not running")
        return EXIT_OK
    if state == "ok":
        print("tracer already running; `axiom trace --stop` stops it")
        return EXIT_OK
    sudo = shutil.which("sudo")
    if sudo is None:
        return fail("sudo not found; it is needed to load eBPF probes")
    bcc = _find_bcc()
    if bcc is None:
        return fail("bcc not found; install your distro's BCC Python bindings (python-bcc)")

    with tempfile.TemporaryDirectory(prefix="axiom-trace-") as tmp:  # 0700
        shim = Path(tmp, "path")
        shim.mkdir()
        (shim / "bcc").symlink_to(bcc)  # expose only bcc, not the whole system site-packages
        try:
            token_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock = open(token_file.with_name("ebpf.lock"), "w")  # noqa: SIM115 - closed below
        except OSError as exc:
            return fail(f"cannot write the token file: {exc}")
        with lock:  # held while the tracer runs, so a second start cannot rotate its token
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return fail("another `axiom trace` is starting or running")
            if not _port_free(port):
                return fail(foreign)
            try:
                if settings.ebpf_token:  # the API uses the env token, so the tracer must too
                    use_file = Path(tmp, "token")
                    _write_token(use_file, settings.ebpf_token)
                else:  # a new token on every start
                    use_file = token_file
                    _write_token(use_file, secrets.token_hex(32))
            except OSError as exc:
                return fail(f"cannot write the token file: {exc}")
            package_root = Path(__file__).resolve().parent.parent
            # The token travels in a 0600 file: never in argv, no sudo env passthrough needed.
            # -P and cwd=/ keep the caller's directory (and its .env) out of the root process.
            cmd = [sudo, "env", f"PYTHONPATH={shim}{os.pathsep}{package_root}", sys.executable]
            cmd += ["-P", "-m", TRACER_MODULE, "--host", "127.0.0.1", "--port", str(port)]
            cmd += ["--uid", str(os.getuid()), "--token-file", str(use_file)]
            for comm in args.comm:
                cmd += ["--comm", comm]
            print("starting the eBPF tracer (Ctrl-C or `axiom trace --stop` stops it)", flush=True)
            # Not subprocess.run: it SIGKILLs the child soon after Ctrl-C, and killing sudo would
            # orphan the root tracer mid-shutdown. It gets the same Ctrl-C, so just wait for it.
            with subprocess.Popen(cmd, cwd="/") as proc:
                try:
                    code = proc.wait()
                except KeyboardInterrupt:
                    proc.wait()
                    return EXIT_OK
    return EXIT_OK if code == 0 else fail(f"tracer exited with status {code}")


# --------------------------------------------------------------------------- check
@dataclass
class Finding:
    """One risky function in scope, with its signals, blast radius and patch candidates."""

    function_id: str
    name: str
    file: str  # repo-relative, posix
    line: int
    end_line: int
    risk: float
    signals: list[str] = field(default_factory=list)
    blast_count: int = 0
    blast_top: list[str] = field(default_factory=list)
    patches: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "function": self.name,
            "file": self.file,
            "line": self.line,
            "end_line": self.end_line,
            "risk": round(self.risk, 4),
            "signals": self.signals,
            "blast_radius": self.blast_count,
            "blast_top": self.blast_top,
            "patches": self.patches,
        }


# No git command may block forever (e.g. a config include that points at a FIFO).
GIT_TIMEOUT = 60.0


class GitError(RuntimeError):
    """A git command failed; `returncode` is None if it never exited."""

    def __init__(self, message: str, returncode: int | None = None) -> None:
        super().__init__(message)
        self.returncode = returncode


# set while running git in a repository the server does not trust (see `untrusted_repo`)
_UNTRUSTED_REPO: ContextVar[bool] = ContextVar("untrusted_repo", default=False)


class GitRepo(NamedTuple):
    """Resolved locations of one repository."""

    git_dir: Path
    common_dir: Path
    work_tree: Path


# the validated repository plus open descriptors for its git and common directories
_PINNED_REPO: ContextVar[tuple[GitRepo, tuple[int, ...]] | None] = ContextVar(
    "pinned_repo", default=None
)
_HAS_FD_PATHS = os.path.isdir("/proc/self/fd") and hasattr(os, "O_PATH")


def _open_dir(path: Path) -> int:
    """Descriptor for the directory `path` itself; RuntimeError if it is now anything else."""
    try:
        return os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise RuntimeError(f"git directory {path} changed: {exc}") from exc


@contextmanager
def pinned_repo(repo: GitRepo) -> Iterator[None]:
    """Make untrusted git calls read exactly `repo`, without discovering it again.

    A `.git` file or symlink changed after `repo` was validated then has no effect: on Linux git
    reaches the directories through descriptors held open here. What is inside them can still
    change, which is what the Landlock sandbox is for.
    """
    fds: list[int] = []
    try:
        if _HAS_FD_PATHS:
            fds += [_open_dir(repo.git_dir), _open_dir(repo.common_dir)]
        token = _PINNED_REPO.set((repo, tuple(fds)))
        try:
            yield
        finally:
            _PINNED_REPO.reset(token)
    finally:
        for fd in fds:
            os.close(fd)


@contextmanager
def untrusted_repo() -> Iterator[None]:
    """Treat the repository as someone else's (server side), for this context.

    Every git call is already inert (`_inert_env`). This also drops every inherited `GIT_*`
    variable, and lets `pinned_repo` fix which repository is read.
    """
    token = _UNTRUSTED_REPO.set(True)
    try:
        yield
    finally:
        _UNTRUSTED_REPO.reset(token)


def _run_git(
    root: Path, args: tuple[str, ...], env: dict[str, str], timeout: float | None = None
) -> str:
    """One git subprocess; GitError with its stderr on failure."""
    timeout = GIT_TIMEOUT if timeout is None else timeout
    pinned = _PINNED_REPO.get()
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            check=False,
            env=env,
            timeout=timeout,
            pass_fds=pinned[1] if pinned else (),
        )
    except OSError as exc:
        raise GitError(f"git is not available: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {' '.join(args)} timed out after {timeout}s") from exc
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed: {err}", proc.returncode)
    return os.fsdecode(proc.stdout)


# Variables that point git at another repository, index or object store, or inject config that
# would override ours. Hooks run with several of them set.
_GIT_REPO_VARS = frozenset(
    {
        "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR",
        "GIT_NAMESPACE", "GIT_CEILING_DIRECTORIES", "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE",
        "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_CONFIG", "GIT_DIFF_OPTS",
    }
)  # fmt: skip


def _sq(text: str) -> str:
    """`text` single-quoted the way git reads GIT_CONFIG_PARAMETERS."""
    return "'" + text.replace("'", "'\\''").replace("!", "'\\!'") + "'"


def _inert_env(
    root: Path, timeout: float | None = None, extra: tuple[tuple[str, str], ...] = ()
) -> dict[str, str]:
    """Environment in which git runs nothing the repository's config names and uses no network.

    Under `untrusted_repo` no `GIT_*` variable is inherited, and under `pinned_repo` git reads
    the validated repository instead of discovering one.

    Covers the lazy fetch of a partial clone (core.sshCommand, remote helpers), hooks, fsmonitor
    and the clean/smudge/process filters applied to working-tree files. Overrides are appended to
    GIT_CONFIG_PARAMETERS: the last value wins, over the repo's and over the caller's own `-c`
    settings. Its 'key'='value' form allows `=` in names. The CLI keeps the caller's settings
    (e.g. safe.directory); `untrusted_repo` drops them with every other `GIT_*` variable, so a
    server needs safe.directory in its system or global git config file.
    """
    untrusted = _UNTRUSTED_REPO.get()
    env = {
        **{
            k: v
            for k, v in os.environ.items()
            if not (k.startswith("GIT_") if untrusted else k in _GIT_REPO_VARS)
        },
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",  # no transport at all; beats protocol.<name>.allow in the repo
        "GIT_TERMINAL_PROMPT": "0",
    }
    if pinned := _PINNED_REPO.get():
        repo, fds = pinned
        dirs = [f"/proc/self/fd/{fd}" for fd in fds] or [str(repo.git_dir), str(repo.common_dir)]
        env |= {
            "GIT_DIR": dirs[0],
            "GIT_WORK_TREE": str(repo.work_tree),
            "GIT_COMMON_DIR": dirs[1],
            "GIT_CEILING_DIRECTORIES": str(root.resolve().parent),
            "GIT_DISCOVERY_ACROSS_FILESYSTEM": "0",
        }
    names = _run_git(root, ("config", "--list", "--name-only", "-z"), env, timeout).split("\0")
    drivers = dict.fromkeys(
        n[len("filter.") : n.rfind(".")]
        for n in names
        if n.startswith("filter.") and n.count(".") > 1
    )
    pairs = [
        ("protocol.allow", "never"),
        ("core.hooksPath", os.devnull),
        ("core.fsmonitor", "false"),
        *extra,
    ]
    for d in drivers:
        pairs += [(f"filter.{d}.{key}", "") for key in ("clean", "smudge", "process")]
        pairs += [(f"filter.{d}.required", "false")]
    overrides = [f"{_sq(key)}={_sq(value)}" for key, value in pairs]
    inherited = env.get("GIT_CONFIG_PARAMETERS")
    env["GIT_CONFIG_PARAMETERS"] = " ".join([inherited, *overrides] if inherited else overrides)
    return env


def _git(
    root: Path,
    *args: str,
    raw: bool = False,
    env: dict[str, str] | None = None,
    timeout: float | None = None,
) -> str:
    """Run a git command on a possibly hostile repository in `root` (see `_inert_env`).

    Output is decoded like a filesystem path (os.fsdecode), so non-UTF-8 file names match the
    paths os.walk returns. `raw` keeps the output unstripped (for NUL-separated -z listings).
    A caller making many calls may pass the `_inert_env(root)` it already built.
    """
    argv = list(args)
    for i, arg in enumerate(argv):
        # a submodule's own config could run commands; "dirty" still reports a moved commit
        if arg in ("diff", "status"):
            argv.insert(i + 1, "--ignore-submodules=dirty")
            break
    out = _run_git(root, tuple(argv), env or _inert_env(root, timeout), timeout)
    return out if raw else out.strip()


def find_repository(root: Path) -> GitRepo:
    """The repository git discovers for `root`, every path resolved."""
    out = _git(
        root,
        *("rev-parse", "--path-format=absolute"),
        *("--absolute-git-dir", "--git-common-dir", "--show-toplevel"),
    )
    return GitRepo(*(Path(line).resolve() for line in out.split("\n")))


def _toplevel(root: Path) -> Path:
    """The work tree holding `root`; RuntimeError if `core.worktree` points somewhere else."""
    top = Path(_git(root, "rev-parse", "--show-toplevel")).resolve()
    if not root.resolve().is_relative_to(top):
        raise RuntimeError(f"git work tree {top} does not contain {root}")
    return top


Record = tuple[str, str, str, str]  # (new file mode, status letter, old path, new path)
_DIFF = (
    *("-c", "core.quotePath=false", "diff", "-z", "--raw", "--no-relative", "--find-renames"),
    # repo config must never make git run a command, not even inside a submodule's work tree
    *("--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"),
)
_SYMLINK = "120000"
_PATHSPEC_BYTES = 60_000  # per git call, far below the argv limit


def _parse_raw(out: str) -> tuple[list[Record], str]:
    """Split `git diff -z --raw [--patch]` output into its records and the patch text."""
    listing, _, patch = out.partition("\0\0")
    fields = iter(listing.rstrip("\0").split("\0") if listing else [])
    records: list[Record] = []
    for meta in fields:
        parts, old = meta.split(), next(fields)
        status = parts[-1][0]
        records.append((parts[1], status, old, next(fields) if status in "RC" else old))
    return records, patch


def _diff_records(root: Path, base: str) -> tuple[list[Record], Path]:
    """Files added/changed/modified/renamed vs `base` (merge-base diff), plus the repo toplevel."""
    top = _toplevel(root)
    try:
        # --end-of-options: a hostile base like "--output=/x" must never be parsed as a flag.
        _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}")
        # -z + quotePath=false: non-ASCII paths come back verbatim, not as "\303\251" quoted text.
        # T: a symlink replaced by a regular file is new code.
        out = _git(
            root,
            *_DIFF,
            "--diff-filter=ACMRT",
            "--end-of-options",
            f"{base}...HEAD",
            raw=True,
        )
    except RuntimeError as exc:
        raise RuntimeError(
            f"{exc}\nIs '{base}' fetched? In CI use `fetch-depth: 0` on actions/checkout."
        ) from exc
    return _parse_raw(out)[0], top


_HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
Changes = dict[Path, list[tuple[int, int]] | None]


def _mark(changed: Changes, path: Path, ranges: list[tuple[int, int]] | None) -> None:
    """Merge `ranges` into the entry of `path`; None (the whole file) absorbs everything."""
    known = changed.get(path, [])
    changed[path] = None if known is None or ranges is None else known + ranges


def _hunk_ranges(section: str) -> list[tuple[int, int]]:
    ranges = []
    for m in _HUNK.finditer(section):
        start, count = int(m[1]), int(m[2] or 1)
        ranges.append((start, start + count - 1) if count else (start, start + 1))
    return ranges


def _batches(groups: Sequence[tuple[str, ...]]) -> Iterator[list[str]]:
    """The paths of `groups` in argv-sized batches that keep each group whole."""
    batch: list[str] = []
    size = 0
    for group in groups:
        paths = list(dict.fromkeys(group))
        batch += paths
        size += sum(len(os.fsencode(p)) + 20 for p in paths)  # room for pathspec magic
        if size >= _PATHSPEC_BYTES:
            yield batch
            batch, size = [], 0
    if batch:
        yield batch


def _filtered(top: Path, paths: list[str]) -> set[str]:
    """Those repo paths with a `filter` attribute (LFS and the like).

    Git diffs them in their stored form (an LFS pointer, say), and with a fresh index never even
    reads the working file, so their hunks say nothing about the lines that get scanned.
    """
    found: set[str] = set()
    for batch in _batches([(p,) for p in paths]):
        out = _git(top, "check-attr", "-z", "filter", "--", *batch, raw=True).split("\0")
        found.update(
            path
            for path, value in zip(out[0::3], out[2::3], strict=False)
            if value not in ("unspecified", "unset")
        )
    return found


def _oversized(top: Path, base: str, edited: list[tuple[str, str]]) -> set[str]:
    """The new paths whose old or working-tree source is over the parser's size limit."""
    from axiom.services import ast_service

    limit = ast_service.MAX_FILE_BYTES
    found = {
        new for _, new in edited if (top / new).is_file() and (top / new).stat().st_size > limit
    }
    if edited:
        rev = _git(top, "merge-base", "--end-of-options", base, "HEAD")
        new_of = dict(edited)
        for paths in _batches([(old,) for old in new_of]):
            out = _git(
                top, "--literal-pathspecs", "ls-tree", "-l", "-z", rev, "--", *paths, raw=True
            )
            for entry in out.split("\0")[:-1]:
                meta, path = entry.split("\t", 1)
                size = meta.split()[-1]
                if size.isdigit() and int(size) > limit:
                    found.add(new_of[path])
    return found


def _uncommitted(top: Path) -> dict[str, str]:
    """Work-tree files at `top` that differ from HEAD: repo path -> status (`??` untracked, with
    `D` deleted, else edited). Untracked files count only when they are source."""
    from axiom.services.ast_service import detect_language

    status = _git(top, "status", "--porcelain", "-z", "--no-renames", "-uall", raw=True)
    return {
        entry[3:]: entry[:2]
        for entry in status.split("\0")
        if entry and (entry[:2] != "??" or detect_language(entry[3:]) is not None)
    }


def changed_hunks(
    root: Path,
    base: str,
    *,
    unseen: Callable[[str], bool] | None = None,
    within: Path | None = None,
) -> Changes:
    """What `base...HEAD` plus the uncommitted edits changed: file path -> changed 1-based
    inclusive line ranges.

    Keys are repo toplevel / repo path (symlinks are not followed); deleted files and symlinks are
    omitted. Ranges are numbered in the working-tree file, i.e. the one that gets scanned. A pure
    deletion after line n is `(n, n + 1)`; a rename without edits is `[]`. None means the whole
    file is new code: added (committed or untracked), type-changed, renamed from another language,
    stored through a git filter, or renamed (or newly symlinked) from a path, relative to the repo
    toplevel, for which `unseen` is true. Raises RuntimeError on git errors.

    With `within`, only work-tree files under it are read: a change outside it counts as a whole
    file, taken from the commits alone.
    """
    from axiom.services.ast_service import detect_language

    records, top = _diff_records(root, base)

    def unscanned(old: str, new: str) -> bool:
        return detect_language(old) != detect_language(new) or (unseen is not None and unseen(old))

    def outside(path: str) -> bool:
        return within is not None and not (top / path).is_relative_to(within)

    changed: Changes = {}
    edited: list[tuple[str, str]] = []  # (old, new) of the sources whose hunks are needed
    filtered = _filtered(
        top, [new for mode, _, _, new in records if mode != _SYMLINK and not outside(new)]
    )
    for mode, status, old, new in records:
        if mode == _SYMLINK:  # no code of its own, unless it exposes a file nothing else scans
            target = (top / new).resolve()
            inside = target.is_file() and target.is_relative_to(top)
            if inside and unscanned(target.relative_to(top).as_posix(), new):
                _mark(changed, target, None)
        elif (
            status in "AT"
            or new in filtered
            or outside(new)
            or (old != new and (outside(old) or unscanned(old, new)))
        ):
            _mark(changed, top / new, None)
        else:
            _mark(changed, top / new, [])
            if detect_language(new):  # never load the blobs of files that are not scanned
                edited.append((old, new))
    # the scan reads the work tree, so edits not committed yet are changes too; outside `within`
    # they belong to someone else's work in a shared checkout and never count
    local = {
        path: st
        for path, st in _uncommitted(top).items()
        if top / path not in changed and "D" not in st and not outside(path)
    }  # a deleted file has no code to scan
    local_filtered = _filtered(top, [p for p, st in local.items() if st != "??"])
    for path, st in local.items():
        unreadable = not os.access(top / path, os.R_OK)  # git cannot diff it; the scan reports it
        if st == "??" or "A" in st or path in local_filtered or unreadable:
            _mark(changed, top / path, None)
        else:
            _mark(changed, top / path, [])
            if detect_language(path):
                edited.append((path, path))
    too_big = _oversized(top, base, edited)  # never diffed: the whole file counts
    for new in too_big:
        _mark(changed, top / new, None)
    for paths in _batches([(old, new) for old, new in edited if new not in too_big]):
        specs = [f":(top,literal){p}" for p in paths]
        out = _git(
            root,
            *_DIFF,
            # --text: a PR must not hide its hunks by marking sources binary in .gitattributes
            *("--patch", "--merge-base", "--text", "--unified=0", "--submodule=short"),
            *("--no-color", "--diff-filter=AMR"),
            *("--end-of-options", base, "--", *specs),
            raw=True,
        )
        # patch sections follow the raw records' order, so no path is ever parsed out of a
        # (possibly quoted) patch header
        found, patch = _parse_raw(out)
        sections = re.split(r"^diff --git ", patch, flags=re.MULTILINE)[1:]
        for (*_, new), section in zip(found, sections, strict=True):
            if top / new in changed:
                _mark(changed, top / new, _hunk_ranges(section))
    return changed


def _overlaps(ranges: list[tuple[int, int]] | None, start: int, end: int) -> bool:
    """Whether lines start..end touch `ranges` (None = the whole file changed)."""
    return ranges is None or any(a <= end and start <= b for a, b in ranges)


_PY_SEPARATOR = re.compile(r"\.|::|/")


def _module_parts(path: Path, top: Path) -> list[str]:
    """Dotted-name segments a file can be imported as (`a/b/__init__.py` -> ['a', 'b'])."""
    parts = list(path.relative_to(top).with_suffix("").parts)
    return parts[:-1] if parts[-1:] in (["__init__"], ["index"]) else parts


def _names_module(target: list[str], module: list[str], language: str) -> bool:
    """Whether the import target can denote the module. Python targets are matched exactly as a
    suffix of the path; other languages may also prefix a package or crate name to it."""
    n = len(module) if language != "python" else len(target)
    n = min(n, len(target))
    return n > 0 and target[-n:] == module[-n:]


def _import_seeds(
    fn: ParsedFunction, module: list[str], names: set[str]
) -> Iterator[tuple[str, str]]:
    """How `fn`'s file sees the values `names` of `module`: (alias, name), alias "" for a bare name.

    Covers `from m import X [as y]`, `import m` + `m.X`, `from m import *` and C includes.
    """
    for local, target in fn.imports.items():
        parts = [p for p in _PY_SEPARATOR.split(target) if p]
        if local.startswith("*") or fn.language in ("c", "cpp"):  # everything is visible by name
            if _names_module(parts, module, fn.language):
                yield from (("", n) for n in names)
            continue
        if parts and parts[-1] in names and _names_module(parts[:-1], module, fn.language):
            yield "", local
        if _names_module(parts, module, fn.language):
            yield from ((local, n) for n in names)


def _base_reader(root: Path, base: str) -> Callable[[Path], str | None]:
    """Source a changed file (resolved path) had at the merge base; None if it was not there."""
    records, top = _diff_records(root, base)
    old_paths = {(top / new).resolve(): old for _, status, old, new in records if status != "A"}
    rev = _git(root, "merge-base", "--end-of-options", base, "HEAD")
    env = _inert_env(root)
    from axiom.services import ast_service

    def read(path: Path) -> str | None:
        if path not in old_paths:
            return None
        name = f"{rev}:{old_paths[path]}"
        try:
            if int(_git(top, "cat-file", "-s", name, env=env)) > ast_service.MAX_FILE_BYTES:
                return None  # too large to parse: treat the file as new
            return _git(top, "show", "--no-textconv", name, raw=True, env=env)
        except RuntimeError:  # e.g. the blob is not in a partial clone: treat the file as new
            return None

    return read


@dataclass
class _Module:
    """One file's module-level bindings and mentions, indexed, plus what a change has reached."""

    bindings: list[Binding] = field(default_factory=list)
    readers_of: dict[str, list[Binding]] = field(default_factory=dict)  # name read -> bindings
    lines: dict[str, list[int]] = field(default_factory=dict)  # name -> lines mentioning it
    reached: set[str] = field(default_factory=set)


_WORD = re.compile(r"[A-Za-z_$][\w$]*")


def _unexplained_names(
    ranges: list[tuple[int, int]],
    source: str,
    mentions: list[tuple[int, str]],
    errors: list[tuple[int, int]],
    spans: list[tuple[int, int]],
) -> set[str]:
    """Names on changed lines that no binding or function accounts for, to be treated as changed.

    On a line inside a parse error the tree cannot be trusted, so every word counts; on a line
    outside all `spans` (bindings and functions), every identifier but member names does.
    """
    lines = source.split("\n")
    changed = {n for a, b in ranges for n in range(a, min(b, len(lines)) + 1)}
    broken = {n for n in changed if any(a <= n <= b for a, b in errors)}
    loose = {n for n in changed - broken if not any(a <= n <= b for a, b in spans)}
    names = {word for n in broken for word in _WORD.findall(lines[n - 1])}
    return names | {name for line, name in mentions if line in loose}


_CHAIN = re.compile(r"[\w$]+(?:\s*(?:\.|::)\s*[\w$]+)+")
_LINK = re.compile(r"\s*(\.|::)\s*")


def _dotted_pairs(source: str) -> set[tuple[str, str]]:
    """(qualifier, name) for every `qualifier.name` / `qualifier::name` in `source`.

    A qualifier starts its chain or follows a `::`, so `x.conf.CMD` is not a use of `conf.CMD`.
    """
    pairs: set[tuple[str, str]] = set()
    for chain in _CHAIN.findall(source):
        parts = _LINK.split(chain)  # [name, separator, name, ...]
        names, separators = parts[0::2], parts[1::2]
        for start in [0, *(i + 1 for i, sep in enumerate(separators) if sep == "::")]:
            for end in range(start + 1, len(names)):
                pairs.add((".".join(names[start:end]), names[end]))
    return pairs


def _changed_values(head: list[Binding], base: list[Binding]) -> set[str]:
    """Names whose assignments differ in code (comments and layout aside) between two versions."""

    def by_name(bindings: list[Binding]) -> dict[str, list[tuple[str, ...]]]:
        found: dict[str, list[tuple[str, ...]]] = {}
        for b in sorted(bindings, key=lambda b: b.line):
            for name in b.names:
                found.setdefault(name, []).append(b.code)
        return found

    new, old = by_name(head), by_name(base)
    return {name for name in new.keys() | old.keys() if new.get(name) != old.get(name)}


def _value_readers(
    changed: Changes,
    functions: list[ParsedFunction],
    top: Path,
    base_source: Callable[[Path], str | None],
) -> set[str]:
    """Ids of functions that read a module-level value whose code the change altered.

    Values derived from it are followed, in its own file and through imports, transitively. Each
    file is parsed once and each name propagated once per file.
    """
    from axiom.services.ast_service import detect_language, get_parser

    by_file: dict[Path, list[ParsedFunction]] = {}
    for fn in functions:
        by_file.setdefault(Path(fn.file_path).resolve(), []).append(fn)
    # reverse import index: a target can only name module `m` if one of its last two parts is m's
    # last part; Go and Java files also see the rest of their directory without an import
    importers: dict[str, dict[Path, None]] = {}
    packages: dict[tuple[Path, str], list[Path]] = {}
    for path, fns in by_file.items():
        language = fns[0].language
        if language in ("go", "java"):
            packages.setdefault((path.parent, language), []).append(path)
        for target in fns[0].imports.values():  # imports are per file
            for part in [p for p in _PY_SEPARATOR.split(target) if p][-2:]:
                importers.setdefault(part, {})[path] = None

    pending: dict[Path, set[tuple[str, str]]] = {path: set() for path in changed}
    queue = deque(pending)
    modules: dict[Path, _Module] = {}
    pairs: dict[str, set[tuple[str, str]]] = {}
    seen: set[tuple[Path, str, str]] = set()
    readers: set[str] = set()

    while queue:
        path = queue.popleft()
        seeds = pending.pop(path)
        module = modules.get(path)
        fresh: set[str] = set()
        start: set[str] = set()
        if module is None:
            module = modules[path] = _Module()
            if detect_language(str(path)) is None:
                continue
            try:
                source = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            module.bindings, mentions, bare, errors = get_parser().module_bindings(
                str(path), source
            )
            for b in module.bindings:
                for name in b.reads:
                    module.readers_of.setdefault(name, []).append(b)
            for line, name in sorted(mentions):
                module.lines.setdefault(name, []).append(line)
            if path in changed:
                old = base_source(path)
                old_bindings = (
                    get_parser().module_bindings(str(path), old).bindings if old is not None else []
                )
                start = _changed_values(module.bindings, old_bindings)
                if ranges := changed[path]:  # None: new file, every binding already counts
                    spans = [(b.line, b.end_line) for b in module.bindings]
                    spans += [
                        (fn.decorator_line or fn.start_line, fn.end_line)
                        for fn in by_file.get(path, [])
                    ]
                    start |= _unexplained_names(ranges, source, bare, errors, spans)
        todo: list[Binding] = []
        via = {(alias, name) for alias, name in seeds if alias}
        for alias, name in via:
            todo += [b for b in module.readers_of.get(name, []) if alias in b.reads]
        start |= {name for alias, name in seeds if not alias}
        while start or todo:
            if not start:
                start = set(todo.pop().names)
            for name in start - module.reached:
                module.reached.add(name)
                fresh.add(name)
                todo += module.readers_of.get(name, [])
            start = set()

        here = by_file.get(path, [])
        for fn in here:
            first = fn.decorator_line or fn.start_line
            for name in fresh:
                lines = module.lines.get(name, [])
                at = bisect.bisect_left(lines, first)
                if at < len(lines) and lines[at] <= fn.end_line:
                    readers.add(fn.id)
                    break
            if via:
                found = pairs.get(fn.id)
                if found is None:
                    found = pairs[fn.id] = _dotted_pairs(fn.source_text)
                if not via.isdisjoint(found):
                    readers.add(fn.id)
        if not fresh:
            continue
        parts = _module_parts(path, top)
        if not parts:
            continue
        others = dict(importers.get(parts[-1], {}))
        siblings: dict[Path, set[tuple[str, str]]] = {}
        for language, alias in (("go", ""), ("java", path.stem)):  # one package per directory
            for other in packages.get((path.parent, language), []):
                others[other] = None
                siblings[other] = {(alias, name) for name in fresh}
        for other in others:
            if other == path:
                continue
            new = set(_import_seeds(by_file[other][0], parts, fresh)) | siblings.get(other, set())
            new = {seed for seed in new if (other, *seed) not in seen}
            if new:
                seen.update((other, *seed) for seed in new)
                if other not in pending:
                    pending[other] = set()
                    queue.append(other)
                pending[other] |= new
    return readers


def _signals(features: dict[str, Any]) -> list[str]:
    raw = features.get("signals") or []
    if isinstance(raw, dict):
        raw = [k for k, v in raw.items() if v]
    return [str(s) for s in raw]


_TEST_DIRS = {"tests", "test", "__tests__", "fixtures", "testdata", "spec", "e2e"}
_TEST_FILE_GLOBS = (
    "test_*.py", "*_test.py", "*_test.go", "*.test.js", "*.test.jsx", "*.test.ts",
    "*.test.tsx", "*.spec.js", "*.spec.jsx", "*.spec.ts", "*.spec.tsx", "*Test.java",
    "*.test.mjs", "*.test.cjs", "*.test.mts", "*.test.cts",
    "*.spec.mjs", "*.spec.cjs", "*.spec.mts", "*.spec.cts",
    "*Tests.java", "conftest.py",
)  # fmt: skip


_NONPROD_DIRS = {
    "examples", "example", "docs", "doc", "demo", "demos", "samples", "sample",
    "benchmarks", "bench",
}  # fmt: skip


def is_nonprod_path(rel: str) -> bool:
    """True for examples/docs/demo/benchmark code under the FIRST segment of a root-relative path.

    Top level only: a real app may legitimately live at `pkg/sample/views.py` or `sample/views.py`
    inside a subproject; test dirs (is_test_path) stay any-depth.
    """
    parts = rel.split("/")
    return len(parts) > 1 and parts[0] in _NONPROD_DIRS


def is_test_path(rel: str) -> bool:
    """True for test/fixture code, judged on the posix path relative to the project root."""
    parts = rel.split("/")
    if any(d in _TEST_DIRS for d in parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(parts[-1], g) for g in _TEST_FILE_GLOBS)


def load_ignore_globs(root: Path, base: str | None = None) -> list[str]:
    """Globs from `.axiomignore` (one per line, `#` comments, blanks skipped).

    With `base`, the file is read from that commit, never the working tree: a PR must not be
    able to exempt itself from the gate by editing .axiomignore.
    """
    try:
        if base:
            text = _git(root, "show", "--end-of-options", f"{base}:./.axiomignore")
        else:
            text = (root / ".axiomignore").read_text(encoding="utf-8")
    except (OSError, RuntimeError):
        return []
    return [
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]


def is_excluded(rel: str, include_tests: bool, globs: list[str]) -> bool:
    """Excluded as test/example code (unless opted in) or by any --exclude/.axiomignore glob."""
    if not include_tests and (is_test_path(rel) or is_nonprod_path(rel)):
        return True
    return any(fnmatch.fnmatch(rel, g) for g in globs)


def run_check(
    root: Path,
    base: str | None,
    top_n: int,
    include_tests: bool = False,
    exclude: list[str] | None = None,
    jobs: int = 1,
    use_cache: bool = False,
    parsed: dict[str, Any] | None = None,
    include_guessed: bool = False,
) -> tuple[list[Finding], dict[str, Any], Path]:
    """Parse the repo, build the graph, and score the in-scope functions. Returns
    (findings sorted by risk desc, summary, path-base used for relative paths).

    `parsed`, if given, is filled with `functions`, `graph` and `scope` so callers can reuse them.
    """
    from axiom.services import recorded_calls
    from axiom.services.ast_service import collect_source_files, looks_vendored
    from axiom.services.gc_pause import gc_paused
    from axiom.services.gnn_service import get_gnn
    from axiom.services.patch_service import PATTERN_SEVERITY
    from axiom.services.predict_service import get_predictor
    from axiom.services.scan_cache import scan_files

    rel_base = root
    scope: set[Path] | None = None
    if base:
        rel_base = Path(_git(root, "rev-parse", "--show-toplevel"))

    cli_globs = exclude or []
    ignore_globs = load_ignore_globs(root, base)

    def unscanned(old: str) -> bool:
        """Whether the gate never looked at repo path `old` (so renaming from it adds code)."""
        before = rel_base.resolve() / old
        old_rel = os.path.relpath(before, root).replace(os.sep, "/")
        return (
            old_rel.startswith("../")
            or is_excluded(old_rel, include_tests, cli_globs + ignore_globs)
            or looks_vendored(before, old_rel, 0, head="")
        )

    hunks: Changes = {}
    if base:
        hunks = changed_hunks(root, base, unseen=unscanned)
        scope = set(hunks)
    files: list[str] = []
    excluded: list[str] = []
    ignored_count = 0
    test_of: dict[str, bool] = {}
    resolved_of: dict[str, Path] = (
        {}
    )  # one resolve() per file: realpath is the hot path on big repos
    vendored: list[str] = []
    for path in collect_source_files(str(root), keep=scope or (), skipped=vendored):
        resolved = resolved_of[path] = Path(path).resolve()
        if not resolved.is_relative_to(root):  # symlink pointing outside the project
            logger.warning("skipping %s: resolves outside %s", path, root)
            continue
        rel_path = resolved.relative_to(root).as_posix()
        test_of[path] = is_test_path(rel_path)
        if is_excluded(rel_path, include_tests, cli_globs):
            excluded.append(path)
        elif any(fnmatch.fnmatch(rel_path, g) for g in ignore_globs):
            ignored_count += 1
        else:
            files.append(path)
    excl_changed = [p for p in excluded if scope is not None and resolved_of[p] in scope]
    tasks = [(p, scope is None or resolved_of[p] in scope, test_of[p]) for p in files]
    tasks += [(p, False, test_of[p]) for p in excl_changed]
    failed: list[tuple[str, str]] = []
    scanned = scan_files(tasks, jobs, _cache_dir(root) if use_cache else None, failed)
    functions = [f for fns, _ in scanned[: len(files)] for f in fns]
    excluded_changed_functions = sum(len(fns) for fns, _ in scanned[len(files) :])
    patches_by_file = {p: c for (p, want, _), (_, c) in zip(tasks, scanned, strict=True) if want}
    with gc_paused():  # one batch run; a server must keep collecting
        graph = get_gnn().build_graph(
            functions,
            is_test=lambda p: test_of.get(p, False),
            cache_dir=_cache_dir(root) if use_cache else None,
        )
    recorded_calls.attach(graph, functions, str(root))
    if parsed is not None:
        parsed.update(functions=functions, graph=graph, scope=scope, top=rel_base)
    predictor = get_predictor()

    base_resolved = rel_base.resolve()

    @functools.cache
    def real(p: str) -> Path:
        return resolved_of.get(p) or Path(p).resolve()

    @functools.cache
    def rel(p: str) -> str:
        try:
            return real(p).relative_to(base_resolved).as_posix()
        except ValueError:
            return Path(p).as_posix()

    gated: set[str] = set()
    if base and scope is not None:
        readers = _value_readers(hunks, functions, rel_base.resolve(), _base_reader(root, base))
        for fn in functions:
            if (changed_file := real(fn.file_path)) in scope:
                first = fn.decorator_line or fn.start_line
                if _overlaps(hunks[changed_file], first, fn.end_line):
                    gated.add(fn.id)
        gated |= readers
        # a reader in an unchanged file is gated too, so its patches have to be detected
        unchanged = (
            {fn.file_path for fn in functions if fn.id in readers}
            - {p for p, want, _ in tasks if want}
            - {p for p, _ in failed}
        )
        extra = [(p, True, test_of[p]) for p in sorted(unchanged)]
        scanned_extra = scan_files(extra, jobs, _cache_dir(root) if use_cache else None, failed)
        patches_by_file.update(
            (p, c) for (p, _, _), (_, c) in zip(extra, scanned_extra, strict=True)
        )

    in_scope = [n for n in graph.nodes.values() if scope is None or n.id in gated]
    in_scope.sort(key=lambda n: n.risk_score, reverse=True)

    findings: list[Finding] = []
    for i, n in enumerate(in_scope):
        cands = [
            c
            for c in patches_by_file.get(n.file_path, [])
            if n.start_line <= getattr(c, "line", 0) <= n.end_line
        ]
        f = Finding(
            function_id=n.id,
            name=n.label,
            file=rel(n.file_path),
            line=n.start_line,
            end_line=n.end_line,
            risk=n.risk_score,
            signals=_signals(n.features),
            patches=[
                {
                    "pattern": c.pattern,
                    "line": c.line,
                    "description": getattr(c, "description", ""),
                    "verified": bool(c.verified),
                    "confidence": c.confidence,
                }
                for c in cands
            ],
        )
        if i < top_n or cands:  # blast radius only where it will be shown
            try:
                radius = predictor.predict_blast_radius(
                    graph, n.id, top_k=50, include_guessed=include_guessed
                )
            except KeyError:
                radius = []
            f.blast_count = len(radius)
            f.blast_top = [r["function_name"] for r in radius[:3]]
        findings.append(f)

    # Module-level findings: patch hits outside every function (e.g. a hardcoded API key).
    spans: dict[str, list[tuple[int, int]]] = {}
    for n in graph.nodes.values():
        spans.setdefault(n.file_path, []).append((n.start_line, n.end_line))
    for fp, cands in sorted(patches_by_file.items()):
        for c in cands:
            line = int(getattr(c, "line", 0) or 0)
            if any(s <= line <= e for s, e in spans.get(fp, [])):
                continue
            if scope is not None and not _overlaps(
                hunks.get(real(fp), []), line, max(line, c.end_line)
            ):
                continue
            sev = PATTERN_SEVERITY.get(c.pattern, 0.5)
            findings.append(
                Finding(
                    function_id=f"module:{fp}:{line}",
                    name="<module>",
                    file=rel(fp),
                    line=line,
                    end_line=line,
                    risk=sev,
                    signals=[c.pattern],
                    patches=[
                        {
                            "pattern": c.pattern,
                            "line": line,
                            "description": getattr(c, "description", ""),
                            "verified": bool(c.verified),
                            "confidence": c.confidence,
                        }
                    ],
                )
            )
    findings.sort(key=lambda f: f.risk, reverse=True)

    summary: dict[str, Any] = {
        "version": __version__,
        "root": str(root),
        "base": base,
        "excluded_files": len(excluded),
        "skipped_vendored": len(vendored),
        "skipped_vendored_files": vendored[:100],
        "ignored_by_axiomignore": ignored_count,
        "excluded_changed_functions": excluded_changed_functions,
        "files_scanned": len(files),
        "functions": len(graph.nodes),
        "functions_in_scope": len(in_scope),
        "health": get_gnn().codebase_health(graph),
    }
    if failed:  # absent when every file was scanned
        summary["failed_files"] = [{"file": rel(p), "error": why} for p, why in failed]
    return findings, summary, rel_base


def _sarif(
    findings: list[Finding],
    threshold: float,
    notes: list[Note] | None = None,
    failed_files: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Render findings as SARIF 2.1.0 (GitHub code scanning compatible); notes are level "note"."""
    rules: dict[str, dict[str, Any]] = {
        "AXIOM-RISK": {
            "id": "AXIOM-RISK",
            "name": "HighRiskFunction",
            "shortDescription": {"text": "Function risk score exceeds threshold"},
        }
    }
    results: list[dict[str, Any]] = []

    def loc(file: str, line: int) -> list[dict[str, Any]]:
        return [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": file},
                    "region": {"startLine": max(line, 1)},
                }
            }
        ]

    for f in findings:
        if f.risk >= threshold:
            sig = f" (signals: {', '.join(f.signals)})" if f.signals else ""
            results.append(
                {
                    "ruleId": "AXIOM-RISK",
                    "level": "warning",
                    "message": {
                        "text": f"{f.name}: risk {f.risk:.2f}, blast radius {f.blast_count}{sig}"
                    },
                    "locations": loc(f.file, f.line),
                }
            )
        for p in f.patches:
            rid = f"AXIOM-{str(p['pattern']).upper().replace('_', '-')}"
            rules.setdefault(
                rid, {"id": rid, "name": str(p["pattern"]), "shortDescription": {"text": rid}}
            )
            tag = "verified patch available" if p["verified"] else "patch candidate"
            results.append(
                {
                    "ruleId": rid,
                    "level": "error" if p["verified"] else "warning",
                    "message": {"text": f"{p['description'] or p['pattern']} ({tag})"},
                    "locations": loc(f.file, int(p["line"] or f.line)),
                }
            )
    for n in notes or []:
        rules.setdefault(
            n.rule, {"id": n.rule, "name": n.rule, "shortDescription": {"text": n.rule}}
        )
        results.append(
            {
                "ruleId": n.rule,
                "level": "note",
                "message": {"text": n.message},
                "locations": loc(n.file, n.line),
            }
        )
    sarif: dict[str, Any] = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "AXIOM",
                        "version": __version__,
                        "informationUri": "https://github.com/PRATHVI9607/AXIOM",
                        "rules": list(rules.values()),
                    }
                },
                "results": results,
            }
        ],
    }
    if failed_files:
        sarif["runs"][0]["invocations"] = [
            {
                "executionSuccessful": False,
                "toolExecutionNotifications": [
                    {"level": "error", "message": {"text": f"{f['file']}: {f['error']}"}}
                    for f in failed_files
                ],
            }
        ]
    return sarif


def _gh_escape(s: str) -> str:
    """Escape a workflow-command message."""
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_prop(s: str) -> str:
    """Escape a workflow-command property value (file=, line=, title=)."""
    return _gh_escape(s).replace(":", "%3A").replace(",", "%2C")


def _failed_lines(broken: list[dict[str, str]]) -> list[str]:
    head = f"{len(broken)} files failed to scan; results are incomplete:"
    return [head, *(f"  {b['file']}: {b['error']}" for b in broken)]


def failed_files(failed: list[tuple[str, str]], root: Path) -> list[dict[str, str]]:
    """`failed` pairs as report entries with paths relative to `root`."""
    return [{"file": os.path.relpath(Path(p).resolve(), root), "error": why} for p, why in failed]


def _render_text(
    findings: list[Finding],
    summary: dict[str, Any],
    threshold: float,
    top: int,
    show_all: bool = False,
) -> str:
    n_patch = sum(len(f.patches) for f in findings)
    n_ver = sum(1 for f in findings for p in f.patches if p["verified"])
    over = sum(1 for f in findings if f.risk >= threshold)
    scope = f"changed vs {summary['base']}" if summary["base"] else "all files"
    lines = [
        f"AXIOM {summary['version']}: {summary['functions']} functions in "
        f"{summary['files_scanned']} files, health {summary['health']} ({scope}: "
        f"{summary['functions_in_scope']} functions"
        + (
            f", {summary['excluded_changed_functions']} changed functions in tests/examples"
            if summary["base"] and summary["excluded_changed_functions"]
            else ""
        )
        + (
            f", {summary['ignored_by_axiomignore']} ignored by .axiomignore"
            if summary["ignored_by_axiomignore"]
            else ""
        )
        + ")",
    ]
    if summary["excluded_files"]:
        lines.append(
            f"{summary['excluded_files']} files excluded as tests/examples "
            "(use --include-tests to scan them)"
        )
    if summary.get("skipped_vendored"):
        lines.append(
            f"{summary['skipped_vendored']} files skipped as minified/vendored "
            "(see skipped_vendored_files in --format json)"
        )
    if broken := summary.get("failed_files"):
        lines.extend(_failed_lines(broken))
    lines.append(f"{over} at/above risk {threshold}; {n_patch} patch candidates ({n_ver} verified)")

    def row(f: Finding) -> None:
        mark = "!" if f.risk >= threshold else " "
        sig = f"  signals: {', '.join(f.signals)}" if f.signals else ""
        callers = f"  callers: {', '.join(f.blast_top)}" if f.blast_top else ""
        lines.append(
            f"{mark} {f.risk:.2f}  {f.name:30.30} {f.file}:{f.line}  "
            f"blast {f.blast_count}{sig}{callers}"
        )
        for p in f.patches:
            v = "verified" if p["verified"] else "unverified"
            lines.append(f"          patch: {p['pattern']} line {p['line']} ({v})")

    shown = [f for f in findings if show_all or f.signals or f.patches]
    if over or n_patch:
        for f in shown[:top]:
            row(f)
    else:
        lines.append(f"No risky changes found ({summary['functions_in_scope']} functions scanned).")
        worth = shown[:3]
        if worth:
            lines.append("Worth a look:")
            for f in worth:
                row(f)
    return "\n".join(lines)


def _check(args: argparse.Namespace, gate: bool) -> int:
    root = Path(args.path).resolve()
    if not root.exists():
        print(f"error: path does not exist: {root}", file=sys.stderr)
        return EXIT_ERROR
    parsed: dict[str, Any] = {}
    try:
        findings, summary, _ = run_check(
            root,
            getattr(args, "base", None),
            args.top,
            getattr(args, "include_tests", False),
            getattr(args, "exclude", None),
            parsed=parsed,
            include_guessed=getattr(args, "include_guessed", False),
            **scan_opts(args),
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:  # unexpected crash must not look like a gate failure (exit 1)
        logger.exception("axiom check crashed")
        print(f"error: unexpected failure: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    notes: list[Note] = []
    if getattr(args, "base", None):  # report-only: never touches `failed` / the exit code
        try:
            notes = _change_notes(root, parsed, **scan_opts(args))
        except Exception as exc:  # notes are advisory: no failure may change the exit code
            logger.warning("insight notes skipped: %s", exc, exc_info=True)
    threshold = args.threshold
    over = [f for f in findings if f.risk >= threshold]
    new_vulns = [f for f in findings if any(p["verified"] for p in f.patches)]
    max_risk = max((f.risk for f in findings), default=0.0)
    failed = gate and (bool(over) or (getattr(args, "fail_on_new", False) and bool(new_vulns)))

    report = {
        **summary,
        "threshold": threshold,
        "max_risk": round(max_risk, 4),
        "findings": [f.to_dict() for f in findings if f.risk >= threshold or f.patches],
        "failed": failed,
        "notes": [n.to_dict() for n in notes],
    }
    fmt = args.format
    if fmt == "json":
        print(json.dumps(report, indent=2))
    elif fmt == "sarif":
        print(json.dumps(_sarif(findings, threshold, notes, summary.get("failed_files")), indent=2))
    elif fmt == "github":
        for f in findings:
            if f.risk >= threshold:
                msg = f"{f.name}: risk {f.risk:.2f}, blast radius {f.blast_count}"
                print(
                    f"::warning file={_gh_prop(f.file)},line={f.line},"
                    f"title=AXIOM risk::{_gh_escape(msg)}"
                )
            for p in f.patches:
                kind = "verified patch available" if p["verified"] else "patch candidate"
                msg = f"{p['description'] or p['pattern']} ({kind})"
                print(
                    f"::warning file={_gh_prop(f.file)},line={int(p['line'] or f.line)},"
                    f"title={_gh_prop('AXIOM ' + str(p['pattern']))}::{_gh_escape(msg)}"
                )
        _print_notes(notes, github=True)
        print(_render_text(findings, summary, threshold, args.top, getattr(args, "all", False)))
    else:
        print(_render_text(findings, summary, threshold, args.top, getattr(args, "all", False)))
        _print_notes(notes)

    if getattr(args, "sarif", ""):
        Path(args.sarif).write_text(
            json.dumps(_sarif(findings, threshold, notes, summary.get("failed_files"))),
            encoding="utf-8",
        )
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    if summary.get("failed_files"):  # an unscanned file must never pass, or look like a finding
        return EXIT_ERROR
    return EXIT_GATE if failed else EXIT_OK


def cmd_check(args: argparse.Namespace) -> int:
    """Offline risk gate: exit 1 if a changed function meets the risk threshold."""
    return _check(args, gate=True)


def cmd_analyze(args: argparse.Namespace) -> int:
    """Report risk for a whole project without gating (alias of `check --no-gate`)."""
    args.base, args.format, args.sarif = None, "text", ""
    return _check(args, gate=False)


# --------------------------------------------------------------------------- search
async def _search(root: Path, query: str, k: int) -> int:
    from axiom.services.ast_service import ASTParser, ParseError, collect_source_files
    from axiom.services.embed_service import Embedder
    from axiom.services.search import search_functions
    from axiom.services.vector_store import VectorStore

    parser, functions, failed = ASTParser(), [], []
    for file in collect_source_files(str(root)):
        try:
            functions.extend(parser.parse_file(file))
        except (ParseError, OSError) as exc:
            failed.append((file, str(exc)))
    embedder = Embedder()
    store = VectorStore(memory_only=True)
    texts = [embedder.build_input(f) for f in functions]
    # batches of 16: a CPU-only Ollama must answer each within the request timeout
    vectors = await embedder.embed_batch_with_source(texts, batch_size=16)
    lexical = any(tag != embedder.tag for _, tag in vectors)
    if not lexical:
        rows = [
            (fn.id, vector, {"file_path": fn.file_path, "content_hash": fn.content_hash})
            for fn, (vector, _) in zip(functions, vectors, strict=True)
        ]
        store.upsert_many("cli", rows, embedder.tag)
    result = await search_functions(
        embedder, store, "cli", functions, query, k, lexical=lexical or embedder.tag == "fallback"
    )
    await embedder.aclose()
    if not result.semantic:
        why = result.hint or "no embedding model in use"
        print(f"note: ranking by shared words only: {why}", file=sys.stderr)
    for fn, score in result.hits:
        rel = fn.file_path.removeprefix(f"{root}{os.sep}")
        print(f"{rel}:{fn.start_line}  {fn.qualified_name or fn.function_name}  {score:.3f}")
    if not result.hits:
        print("no functions found", file=sys.stderr)
    for file, reason in failed:
        print(f"error: could not scan {file}: {reason}", file=sys.stderr)
    return EXIT_ERROR if failed else EXIT_OK


def cmd_search(args: argparse.Namespace) -> int:
    """Find functions matching a plain-language description."""
    root = Path(args.path).resolve()
    if not root.is_dir():
        print(f"error: not a directory: {root}", file=sys.stderr)
        return EXIT_ERROR
    if not args.query.strip() or len(args.query) > 500 or not 1 <= args.k <= 50:
        print("error: query must be 1-500 characters and -k 1-50", file=sys.stderr)
        return EXIT_ERROR
    return asyncio.run(_search(root, args.query.strip(), args.k))


# --------------------------------------------------------------------------- insights
SECTIONS = ("dead", "imports", "cycles", "hotspots", "modules", "clones")
_ROWS = 10  # rows per text section; the JSON format has everything
_CONF = {"low": 0, "medium": 1, "high": 2}
_DEAD_WHY = {
    "high": "nothing mentions it anywhere; check, then delete.",
    "medium": "no entry point reaches it; check outside and dynamic use before deleting.",
    "low": "it is named or may be dispatched to somewhere; check before deleting.",
}
_HELP = {
    "dead": "Dead code: unproven candidates, functions no entry point reaches. "
    "They mislead readers and hide bugs; delete one, or add the test that proves it is needed.",
    "imports": "Unused imports: names imported but never used. They slow startup and confuse "
    "readers; remove them.",
    "cycles": "Call cycles: files whose functions call each other in a loop, so a change in one "
    "can break all of them. Cut one edge to break the loop.",
    "hotspots": "Hotspots: functions many others depend on, weighted by risk. A bug here spreads "
    "far; test and review these first.",
    "modules": "Unstable modules: files that depend on many others while few depend on them. "
    "They break whenever a dependency changes.",
    "clones": "Duplicates: near-identical functions. A fix applied to one copy is silently "
    "missing from the others; extract a shared function.",
}


@dataclass
class Note:
    """A report-only insight (never gates): rule id, repo-relative file, line, plain message."""

    rule: str
    file: str
    line: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"rule": self.rule, "file": self.file, "line": self.line, "message": self.message}


def _cache_dir(root: Path) -> Path:
    """Scan cache location: $AXIOM_CACHE_DIR/v1, else <root>/.axiom/cache/v1."""
    from axiom.core.config import get_settings

    env = get_settings().cache_dir
    return (Path(env) if env else root / ".axiom" / "cache") / "v1"


def scan_opts(args: argparse.Namespace) -> dict[str, Any]:
    """`jobs` / `use_cache` keyword args from the parsed CLI flags (serial + uncached if absent)."""
    return {
        "jobs": getattr(args, "jobs", None) or 1,
        "use_cache": not getattr(args, "no_cache", True),
    }


def load_project(
    root: Path,
    jobs: int = 1,
    use_cache: bool = False,
    failed: list[tuple[str, str]] | None = None,
    canonical_root: bool = False,
    facts: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[Any], Any]:
    """Parse every source file under `root` (tests included: test-only callers keep code alive).

    Files that could not be scanned are appended to `failed` as (path, reason).
    `canonical_root`: see `collect_source_files`. `facts`: filled for test selection.
    """
    from axiom.services.ast_service import collect_source_files
    from axiom.services.gc_pause import gc_paused
    from axiom.services.gnn_service import get_gnn
    from axiom.services.scan_cache import scan_files

    test_of = {
        p: is_test_path(r.relative_to(root).as_posix())
        for p in collect_source_files(str(root), canonical_root=canonical_root)
        if (r := Path(p).resolve()).is_relative_to(root)
    }  # a symlink pointing outside the project is skipped
    tasks = [(p, False, t) for p, t in test_of.items()]
    cache = _cache_dir(root) if use_cache else None
    scanned = scan_files(tasks, jobs, cache, failed, facts)
    functions = [f for fns, _ in scanned for f in fns]
    with gc_paused():
        graph = get_gnn().build_graph(
            functions,
            is_test=lambda p: test_of.get(p, False),
            cache_dir=_cache_dir(root) if use_cache else None,
        )
    return functions, graph


def compute_insights(
    root: Path,
    functions: list[Any],
    graph: Any,
    only: set[str],
    include_tests: bool = False,
    include_guessed: bool = False,
) -> dict[str, Any]:
    """Run the requested analyses; every path in the result is relative to `root`."""
    from axiom.services import insights as ins
    from axiom.services.gc_pause import gc_paused
    from axiom.services.insights_view import present_cycles, present_dead, present_paths, stripper

    r = str(root)
    rel = stripper(r)
    ignore = load_ignore_globs(root)

    def keep(path: str) -> bool:
        if any(fnmatch.fnmatch(path, g) for g in ignore):
            return False
        return include_tests or not (is_test_path(path) or is_nonprod_path(path))

    out: dict[str, Any] = {}
    if only & {"dead"}:
        with gc_paused():
            dead = ins.dead_code(graph, functions, root=r)
        out["dead"] = [d for d in present_dead(dead, functions) if keep(d["file_path"])]
        out["dead_files"] = [
            d for d in ins.dead_files(graph, functions, dead, root=r) if keep(d["file_path"])
        ]
    if "imports" in only:
        found: list[dict[str, Any]] = []
        for fp in sorted({f.file_path for f in functions if f.language == "python"}):
            if not keep(rel(fp)):
                continue
            try:
                text = Path(fp).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            found.extend(ins.unused_imports(text, "python", rel(fp)))
        out["unused_imports"] = found
    if "cycles" in only:
        cyc = present_cycles(
            ins.cycles(graph, level="file", include_guessed=include_guessed), "file", r
        )
        out["cycles"] = [c for c in cyc if any(keep(n) for n in c["nodes"])]
    if "hotspots" in only:
        hs = present_paths(
            ins.hotspots(graph, top=50, include_guessed=include_guessed), r, "file_path"
        )
        out["hotspots"] = [h for h in hs if keep(h["file_path"])][:_ROWS]
    if "modules" in only:
        mods = ins.modules(graph, root=r, functions=functions)
        nodes = [n for n in mods["nodes"] if keep(n["file"])]
        names = {n["file"] for n in nodes}
        out["modules"] = {
            "nodes": nodes,
            "edges": [e for e in mods["edges"] if e["source"] in names and e["target"] in names],
        }
    if "clones" in only:
        groups = []
        for g in ins.clones(functions):
            ms = [
                {**m, "file_path": rel(m["file_path"])}
                for m in g["members"]
                if keep(rel(m["file_path"]))
            ]
            if len(ms) > 1:
                groups.append({**g, "members": ms})
        out["clones"] = groups
    return out


def _cycle_text(c: dict[str, Any]) -> str:
    """'a.py → b.py → a.py. Cut b.py → a.py: <how>' in plain English."""
    txt = f"cycle: {' → '.join(c['example_path'])}."
    sug = c["break_suggestions"]
    if sug:
        more = f" (+{len(sug) - 1} more cut points)" if len(sug) > 1 else ""
        txt += f" Cut {sug[0]['source']} → {sug[0]['target']}: {sug[0]['hint']}{more}"
    if not c.get("minimal", True):
        txt += " (Cycle too large to minimise: some suggested cuts may be unnecessary.)"
    return txt


def _clone_text(g: dict[str, Any]) -> str:
    where = ", ".join(
        f"{m['name']} in {m['file_path']}:{m['start_line']}" for m in g["members"][:4]
    )
    extra = f" (+{len(g['members']) - 4} more)" if len(g["members"]) > 4 else ""
    how = "same code" if g["kind"] == "exact" else f"{g['similarity']:.0%} similar"
    n = len(g["members"])
    return f"duplicate ({how}, {n} copies): {where}{extra}. Extract one shared function."


def _dead_text(d: dict[str, Any]) -> str:
    return (
        f"dead candidate ({d['confidence']}): {d['name']} in {d['file_path']}:{d['line']} "
        f"— {_DEAD_WHY[d['confidence']]}"
    )


def notes_from(
    data: dict[str, Any],
    touched: Callable[[str], bool] = lambda _p: True,
    show: Callable[[str], str] = lambda p: p,
) -> list[Note]:
    """Findings as notes; only those touching a file for which `touched(rel)` holds."""
    notes: list[Note] = []
    for d in data.get("dead", []):
        if touched(d["file_path"]):
            notes.append(Note("AXIOM-DEAD-CODE", show(d["file_path"]), d["line"], _dead_text(d)))
    for u in data.get("unused_imports", []):
        if touched(u["file_path"]):
            msg = f"unused import: {u['name']} in {u['file_path']}:{u['line']} — remove it."
            notes.append(Note("AXIOM-UNUSED-IMPORT", show(u["file_path"]), u["line"], msg))
    for c in data.get("cycles", []):
        hit = next((n for n in c["nodes"] if touched(n)), None)
        if hit:
            notes.append(Note("AXIOM-CYCLE", show(hit), 1, _cycle_text(c)))
    for g in data.get("clones", []):
        for m in g["members"]:
            if touched(m["file_path"]):
                notes.append(
                    Note("AXIOM-DUPLICATE", show(m["file_path"]), m["start_line"], _clone_text(g))
                )
    return notes


def _print_notes(notes: list[Note], github: bool = False) -> None:
    """Report-only notes: `::notice` annotations for GitHub, else a plain-English section."""
    if github:
        for n in notes:
            print(
                f"::notice file={_gh_prop(n.file)},line={n.line},"
                f"title={_gh_prop(n.rule)}::{_gh_escape(n.message)}"
            )
    elif notes:
        print("\nNotes on the files you changed (report only; they never fail the build):")
        for n in notes[: _ROWS * 2]:
            print(f"  {n.message}")
        if len(notes) > _ROWS * 2:
            print(f"  ... {len(notes) - _ROWS * 2} more (use --format json)")


def _change_notes(root: Path, parsed: dict[str, Any], **scan: Any) -> list[Note]:
    """Dead code / cycles / duplicates that touch the files changed vs the base.

    Reuses what run_check already parsed (`parsed`); the test files, needed only for dead-code
    liveness, are parsed (via the cache and pool) only when there are dead candidates.
    """
    scope, top = parsed["scope"], parsed["top"]
    if not scope:
        return []
    functions, graph = parsed["functions"], parsed["graph"]
    data = compute_insights(root, functions, graph, {"dead", "cycles", "clones"})

    def touched(rel: str) -> bool:
        return (root / rel).resolve() in scope

    if any(touched(d["file_path"]) for d in data.get("dead", [])):
        all_f, all_g = load_project(root, **scan)  # tests count: test-only callers keep code alive
        data["dead"] = compute_insights(root, all_f, all_g, {"dead"})["dead"]

    def show(rel: str) -> str:
        return (root / rel).resolve().relative_to(top.resolve()).as_posix()

    return notes_from(data, touched, show)


def _section(title: str, rows: list[str], total: int | None = None) -> list[str]:
    name, why = _HELP[title].split(": ", 1)
    out = ["", f"== {name} ==", f"  {why[0].upper()}{why[1:]}"]
    out += [f"  {r}" for r in rows[:_ROWS]] or ["  none found."]
    n = total if total is not None else len(rows)
    if n > _ROWS:
        out.append(f"  ... {n - _ROWS} more (use --format json for all)")
    return out


def render_insights(data: dict[str, Any], root: Path, n_funcs: int, only: set[str]) -> str:
    """Self-explanatory text: each section opens with what it is, why it matters, what to do."""
    lines = [f"AXIOM insights for {root} ({n_funcs} functions analysed)"]
    if "dead" in only:
        rows = [_dead_text(d) for d in data["dead"]]
        rows += [
            f"dead file: {f['file_path']} — every function in it is unused and nothing imports it; "
            "check, then delete the file."
            for f in data["dead_files"]
        ]
        lines += _section("dead", rows)
    if "imports" in only:
        rows = [
            f"unused import: {u['name']} in {u['file_path']}:{u['line']} — never used; remove it."
            for u in data["unused_imports"]
        ]
        lines += _section("imports", rows)
    if "cycles" in only:
        lines += _section("cycles", [_cycle_text(c) for c in data["cycles"]])
    if "hotspots" in only:
        rows = [
            f"hotspot: {h['name']} in {h['file_path']} — {h['fan_in']} caller(s), risk "
            f"{h['risk_score']:.2f}; a bug here spreads far, so test it first."
            for h in data["hotspots"]
            if h["fan_in"]
        ]
        lines += _section("hotspots", rows)
    if "modules" in only:
        live = [
            n
            for n in data["modules"]["nodes"]
            if n["ca"] > 0
            and n["ce"] >= 2
            and n["instability"] >= 0.7  # entry points aren't "unstable"
        ]
        live.sort(key=lambda n: (-n["instability"], -n["ce"], n["file"]))
        rows = [
            f"unstable: {n['file']} — depends on {n['ce']} files, used by {n['ca']} "
            f"(instability {n['instability']:.2f}); keep it thin or move logic to stable modules."
            for n in live
        ]
        lines += _section("modules", rows)
    if "clones" in only:
        lines += _section("clones", [_clone_text(g) for g in data["clones"]])
    return "\n".join(lines)


def _parse_only(raw: str | None) -> set[str]:
    """`--only a,b` -> set; ValueError names the unknown section."""
    if not raw:
        return set(SECTIONS)
    picked = {p.strip() for p in raw.split(",") if p.strip()}
    bad = picked - set(SECTIONS)
    if bad:
        raise ValueError(
            f"unknown section(s) {', '.join(sorted(bad))}; choose from {', '.join(SECTIONS)}"
        )
    return picked


def _insight_root(path: str) -> Path | None:
    root = Path(path).resolve()
    if not root.is_dir():
        print(f"error: not a directory: {root}", file=sys.stderr)
        return None
    return root


def cmd_insights(args: argparse.Namespace) -> int:
    """Dead code, cycles, hotspots, unstable modules, duplicates. Exit 2 on scan errors, else 0."""
    root = _insight_root(args.path)
    if root is None:
        return EXIT_ERROR
    try:
        only = _parse_only(args.only)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    failed: list[tuple[str, str]] = []
    functions, graph = load_project(root, **scan_opts(args), failed=failed)
    data = compute_insights(root, functions, graph, only, args.include_tests, args.include_guessed)
    broken = failed_files(failed, root)
    if broken:
        data["failed_files"] = broken
    if args.format == "json":
        print(json.dumps(data, indent=2))
    elif args.format == "sarif":
        print(json.dumps(_sarif([], 1.0, notes_from(data), broken), indent=2))
    else:
        print(render_insights(data, root, len(functions), only))
        if broken:
            print("\n".join(_failed_lines(broken)))
    return EXIT_ERROR if broken else EXIT_OK


def cmd_deadcode(args: argparse.Namespace) -> int:
    """List dead functions and files at or above --min-confidence. Exit 2 if a file failed."""
    root = _insight_root(args.path)
    if root is None:
        return EXIT_ERROR
    failed: list[tuple[str, str]] = []
    functions, graph = load_project(root, failed=failed)
    data = compute_insights(root, functions, graph, {"dead"}, args.include_tests)
    broken = failed_files(failed, root)
    if broken:
        data["failed_files"] = broken
    keep = _CONF[args.min_confidence]
    data["dead"] = [d for d in data["dead"] if _CONF[d["confidence"]] >= keep]
    if args.format == "json":
        print(json.dumps(data, indent=2))
    else:
        print(render_insights(data, root, len(functions), {"dead"}))
        if broken:
            print("\n".join(_failed_lines(broken)))
    return EXIT_ERROR if broken else EXIT_OK


def _removed_files(root: Path, base: str) -> set[Path]:
    """Paths deleted, renamed away or changed in type vs `base` (which must already be verified),
    or deleted in the work tree."""
    top = _toplevel(root)
    out = _git(
        root,
        *_DIFF,
        "--no-renames",
        "--diff-filter=DT",
        "--end-of-options",
        f"{base}...HEAD",
        raw=True,
    )
    local = {  # deleted, not committed yet, inside the project (see `changed_hunks`)
        top / p
        for p, st in _uncommitted(top).items()
        if "D" in st and (top / p).is_relative_to(root.resolve())
    }
    return {top / old for _, _, old, _ in _parse_raw(out)[0]} | local


def _impact_changes(root: Path, base: str) -> Changes:
    """Changed files -> changed line ranges for test impact; None = the whole file."""
    # `changed_hunks` says [] for a file without edited lines (a pure rename or a mode change).
    # No line can narrow the selection then, so the whole file counts; the old name of a rename
    # is reported by `_removed_files` and runs everything.
    changes: Changes = {
        p: ranges or None for p, ranges in changed_hunks(root, base, within=root.resolve()).items()
    }
    # `changed_hunks` leaves symlinks out; a new or retargeted link changes what gets read
    records, top = _diff_records(root, base)
    changes |= {top / new: None for mode, _, _, new in records if mode == _SYMLINK}
    return changes


def _base_sources(root: Path, base: str, paths: set[Path]) -> dict[Path, str | None]:
    """Each source file of `paths` as it was at the merge base (absent = it did not exist).

    None stands for a file over the parser's size limit, which is never read.
    """
    from axiom.services import ast_service

    top = _toplevel(root)
    fork = _git(root, "merge-base", "--end-of-options", base, "HEAD")  # `base` already verified
    out: dict[Path, str | None] = {}
    for path in paths:
        if ast_service.detect_language(str(path)) is None:
            continue
        name = f"{fork}:{path.relative_to(top).as_posix()}"
        if _git(root, "ls-tree", "--name-only", fork, "--", str(path)):
            small = int(_git(root, "cat-file", "-s", name)) <= ast_service.MAX_FILE_BYTES
            out[path] = _git(root, "cat-file", "blob", name, raw=True) if small else None
    return out


def impact_inputs(
    root: Path, base: str, listed: Iterable[str] = ()
) -> tuple[dict[str, list[tuple[int, int]] | None], dict[str, str | None]]:
    """What `changed_ids` needs for a change vs `base`: (changes, old source), root-relative.

    `listed` files (for example uncommitted edits) count as changed as a whole. Raises
    RuntimeError on git errors.
    """
    changes = _impact_changes(root, base)
    changes |= dict.fromkeys(_removed_files(root, base))
    changes |= dict.fromkeys((root / name).resolve() for name in listed)
    old = _base_sources(root, base, {p for p in changes if p.is_relative_to(root)})
    # files above the project root too: that is where a monorepo keeps lockfiles and config
    files = {
        Path(os.path.relpath(p, root)).as_posix(): ranges
        for p, ranges in changes.items()
        if p.is_relative_to(root) or p.parent in root.parents
    }
    return files, {p.relative_to(root).as_posix(): text for p, text in old.items()}


def merge_base(root: Path, base: str) -> str:
    """The commit `base...HEAD` is measured from (`base` must already be verified)."""
    return _git(root, "merge-base", "--end-of-options", base, "HEAD")


def _tree_state(root: Path) -> tuple[str, list[str], dict[str, tuple[int, int] | None]]:
    """What the work tree is now: HEAD, the uncommitted files, and a stamp of each tracked one.

    Stamps (mtime, size), HEAD's log included, also show a change that was undone again.
    """
    repo = find_repository(root)
    top = _toplevel(root)
    dirty = list(_uncommitted(top))
    stamps: dict[str, tuple[int, int] | None] = {}
    names = _git(top, "ls-files", "-z", raw=True).split("\0")
    for path in [repo.git_dir / "logs" / "HEAD", *(top / n for n in names if n)]:
        try:
            st = path.lstat()
            stamps[os.path.relpath(path, top)] = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamps[os.path.relpath(path, top)] = None
    return _git(root, "rev-parse", "HEAD"), dirty, stamps


def record_coverage(root: Path, data: Path, command: Sequence[str]) -> Path:
    """Run the tests with `command` in `root` and tie the coverage `data` they write to HEAD.

    Returns the sidecar. RuntimeError if the work tree is not a clean commit, changes while the
    tests run (a checkout, an edit), or the command does not end normally.
    """
    from axiom.services import coverage_select as cov

    before = _tree_state(root)
    if before[1]:
        raise RuntimeError(f"uncommitted changes ({', '.join(before[1][:5])}): commit them first")
    target = data.with_name(data.name + cov.SIDECAR_SUFFIX)
    try:  # data left by an earlier run must never be tied to this commit
        if data.exists():
            with data.open("rb") as fh:
                if fh.read(16) != b"SQLite format 3\0":
                    raise RuntimeError(f"{data} is not a coverage data file: not overwriting it")
            data.unlink()
        target.unlink(missing_ok=True)
        done = subprocess.run(
            list(command), cwd=root, env={**os.environ, "COVERAGE_FILE": str(data)}, check=False
        )
    except OSError as exc:
        raise RuntimeError(f"cannot run {command[0]}: {exc}") from exc
    if done.returncode not in (0, 1):  # 1: some tests failed, the run is still complete
        raise RuntimeError(f"the test command exited with {done.returncode}")
    after = _tree_state(root)
    if after != before:
        moved = [n for n, stamp in after[2].items() if before[2].get(n) != stamp]
        what = ", ".join([*after[1], *moved][:5]) or "HEAD"
        raise RuntimeError(f"the work tree changed while the tests ran ({what}): run them again")
    try:
        content = data.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"the command wrote no coverage data to {data}") from exc
    sidecar = cov.sidecar_text(before[0], content, str(root))
    try:
        cov.load(content, sidecar.encode())  # fail now, not at the next selection
    except cov.CoverageUnusable as exc:
        raise RuntimeError(f"{data}: {exc}") from exc
    target.write_text(sidecar, encoding="utf-8")
    return target


def _read_coverage(root: Path, given: str | None) -> Any:
    """The CLI's coverage: `Recorded`, why it cannot be used (str), or None if there is none."""
    from axiom.services import coverage_select as cov

    data = Path(given).resolve() if given else root / cov.DATA_NAME
    if not given and not data.is_file():
        return None
    try:
        if data.stat().st_size > cov.MAX_DATA_BYTES:
            return cov.TOO_LARGE
        sidecar = data.with_name(data.name + cov.SIDECAR_SUFFIX)
        if not sidecar.is_file():
            return "not recorded; run `axiom impact --record-coverage` right after the tests"
        return cov.load(data.read_bytes(), sidecar.read_bytes())
    except OSError as exc:
        return f"cannot read {data.name}: {exc.strerror}"
    except cov.CoverageUnusable as exc:
        return str(exc)


def cmd_record(args: argparse.Namespace) -> int:
    """Run the project's tests and keep which functions called which. Exit 2 on errors."""
    from axiom.services import recorded_calls as rec

    root = _insight_root(args.path)
    if root is None:
        return EXIT_ERROR
    try:
        if not args.test_command:
            raise RuntimeError("give the test command: axiom record -- pytest")
        before = {f.id: f.content_hash for f in load_project(root)[0]}
        raws = rec.run(root, args.test_command)
        functions, _ = load_project(root)
        if before != {f.id: f.content_hash for f in functions}:
            raise RuntimeError("the code changed while the tests ran: run them again")
        text = rec.merge(raws, functions, str(root))
        if len(text.encode()) > rec.MAX_BYTES:
            raise RuntimeError("the recording is too large: record a part of the tests")
        out = root / rec.NAME
        if out.parent.is_symlink():
            raise RuntimeError(f"{out.parent} is a link: not writing through it")
        out.parent.mkdir(exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=out.parent, prefix="calls-")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(temporary, out)  # never half a recording, never through a link
    except (RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    seen = sum(bool(raw) for raw in rec.match(text.encode(), functions, str(root)).tests.values())
    print(f"recorded: {out} ({seen} of {len(functions)} functions ran)")
    return EXIT_OK


def _named_function(functions: list[Any], root: Path, name: str, ids: dict[str, str]) -> Any:
    """The product function called `path::Qualified.name`, or `name` alone if only one has it.

    `path:line` is the innermost function there; `ids` (by function id) also name one.
    """
    path, _, wanted = name.rpartition("::")
    place, _, number = name.rpartition(":")
    line = int(number) if not path and number.isascii() and number.isdigit() else None

    def rel(f: Any) -> str:
        return Path(f.file_path).relative_to(root).as_posix()

    def named(f: Any) -> bool:
        if line is not None:
            return rel(f) == place and (f.decorator_line or f.start_line) <= line <= f.end_line
        if path:
            return rel(f) == path and f.qualified_name == wanted
        return name in (f.qualified_name, f.function_name, ids[f.id])

    found = [f for f in functions if f.language == "python" and named(f)]
    found = [f for f in found if not is_test_path(rel(f))]
    if found and line is not None:
        found = [max(found, key=lambda f: f.start_line)]
    if len(found) == 1:
        return found[0]
    names = [f"{rel(f)}:{f.start_line} ({f.qualified_name})" for f in found]
    raise RuntimeError(
        f"{name} could be any of: {', '.join(names)}" if found else f"no Python function {name}"
    )


@contextmanager
def _clean_exit_on_sigterm() -> Iterator[None]:
    """Let SIGTERM unwind, so that the tests are stopped and the copies removed."""

    def leave(*_: Any) -> None:
        sys.exit(128 + signal.SIGTERM)

    before = signal.signal(signal.SIGTERM, leave)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


def cmd_break(args: argparse.Namespace) -> int:
    """Break one function in a copy of the project and report what fails with it."""
    from axiom.services import break_run, recorded_calls
    from axiom.services.ast_service import function_id
    from axiom.services.predict_service import get_predictor

    root = _insight_root(args.path)
    if root is None:
        return EXIT_ERROR

    def say(text: str) -> None:
        print(f"axiom break: {text}", file=sys.stderr)

    try:
        if not args.test_command:
            raise RuntimeError("give the test command: axiom break app.py::func -- pytest")
        with (
            _clean_exit_on_sigterm(),
            tempfile.TemporaryDirectory(prefix="axiom-break-") as tmp,
        ):
            say("copying the project")
            copy = break_run.copy_project(root, Path(tmp).resolve())
            functions, graph = load_project(copy)
            if (recording := root / recorded_calls.NAME).is_file():
                (copy / ".axiom").mkdir()
                shutil.copyfile(recording, copy / recorded_calls.NAME)
                recorded_calls.attach(graph, functions, str(copy))

            def rel(f: Any) -> str:
                return Path(f.file_path).relative_to(copy).as_posix()

            # the ids these functions have in the project itself: an id depends on the path
            same_name: Counter[tuple[str, str]] = Counter()
            original: dict[str, str] = {}
            for f in functions:
                place = (f.file_path, f.qualified_name)
                original[f.id] = function_id(str(root / rel(f)), place[1], same_name[place])
                same_name[place] += 1
            target = _named_function(functions, copy, args.function, original)

            start = f"{rel(target)}:{target.decorator_line or target.start_line}"
            out = break_run.run(root, copy, args.test_command, start, say)
            find = recorded_calls.finder(functions, str(copy))
            product = {f.id: f for f in functions if not is_test_path(rel(f))}

            def ids(names: set[str]) -> set[str]:
                found = {functions[i].id for n in names if (i := find(n)) is not None}
                return (found & product.keys()) - {target.id}

            broke = ids(out.broke)
            copes = ids(out.tried) - broke
            said = get_predictor().predict_blast_radius(graph, target.id, top_k=len(functions))
            unproven = [r["function_id"] for r in said if r["function_id"] in product]
            unproven = [i for i in unproven if i not in broke | copes]

            def listed(chosen: Iterable[str]) -> list[dict[str, Any]]:
                rows = [product[i] for i in chosen]
                return [
                    {
                        "function": f.qualified_name,
                        "file": rel(f),
                        "line": f.start_line,
                        "function_id": original[f.id],
                    }
                    for f in rows
                ]

            def by_place(i: str) -> tuple[str, int]:
                return rel(product[i]), product[i].start_line

            result: dict[str, Any] = {
                "target": f"{rel(target)}::{target.qualified_name}",
                "breaks": listed(sorted(broke, key=by_place)),
                "copes": listed(sorted(copes, key=by_place)),
                "possible": listed(unproven),
                "tests_run": len(out.tests),
                "tests_failed": out.failed,
                "rounds": out.rounds,
                "complete": out.finished,
                "hung": out.hung,
            }
    except (RuntimeError, OSError, shutil.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    if args.format == "json":
        print(json.dumps(result, indent=2))
        return EXIT_OK
    print(f"{result['target']} was made to fail in a copy. Your files were not changed.")
    print(f"{len(out.tests)} tests run it, {len(out.failed)} of them fail with it.")
    if not out.finished:
        why = "the tests hung" if out.hung else f"stopped after {out.rounds} broken runs"
        print(f"INCOMPLETE: {why}. More callers may break than listed here.")
    for key, title in (
        ("breaks", "Breaks with it (seen)"),
        ("copes", "Calls it and copes (seen)"),
        ("possible", "May break: predicted, but no test showed it"),
    ):
        rows = result[key]
        print(f"\n{title}: {len(rows)}")
        shown = rows if key == "breaks" else rows[:20]
        for r in shown:
            print(f"  {r['file']}:{r['line']} {r['function']}")
        if len(rows) > len(shown):
            print(f"  ... and {len(rows) - len(shown)} more (--format json lists all)")
    return EXIT_OK


def cmd_impact(args: argparse.Namespace) -> int:
    """Tests that exercise code changed vs --base. Exit 2 on git or scan errors, else 0."""
    from axiom.services import coverage_select
    from axiom.services import insights as ins
    from axiom.services.gc_pause import gc_paused
    from axiom.services.insights_view import changed_ids, present_impact, stripper

    root = _insight_root(args.path)
    if root is None:
        return EXIT_ERROR
    if args.record_coverage:
        try:
            data = Path(args.coverage).resolve() if args.coverage else root / ".coverage"
            if not args.test_command:
                raise RuntimeError(
                    "give the test command: axiom impact --record-coverage -- "
                    "pytest --cov=. --cov-context=test"
                )
            print(f"recorded: {record_coverage(root, data, args.test_command)}")
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_ERROR
        return EXIT_OK
    if args.base is None:
        print("error: --base is required", file=sys.stderr)
        return EXIT_ERROR
    try:
        files, before = impact_inputs(root, args.base)
        commit = merge_base(root, args.base)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    failed: list[tuple[str, str]] = []
    facts: dict[str, dict[str, Any]] = {}
    functions, graph = load_project(root, failed=failed, facts=facts, **scan_opts(args))
    r = str(root)
    rel = stripper(r)

    def is_test(path: str) -> bool:
        return is_test_path(rel(path))

    changed = changed_ids(functions, files, set(), r, is_test=is_test, base=before)
    recorded = _read_coverage(root, args.coverage)
    res, mode, note = None, "safe", None
    if args.mode == "fast":
        direct = present_impact(ins.direct_impact(graph, functions, changed, is_test=is_test), r)
        picked = coverage_select.fast(
            direct, recorded, commit, functions, changed, before, root=r, is_test=is_test
        )
        if isinstance(picked, str):
            note = f"{picked}: using safe mode"
        else:
            res, mode, note = picked, "fast", coverage_select.FAST_NOTE
    if res is None:
        with gc_paused():
            picked = ins.test_impact(
                graph, functions, changed, is_test=is_test, root=r, facts=facts
            )
        res = present_impact(picked, r)
        res = coverage_select.apply(
            res, recorded, commit, functions, changed, before, root=r, is_test=is_test
        )
    res["mode"], res["mode_note"] = mode, note
    if note:
        print(note, file=sys.stderr)
    if res["coverage"]["reason"]:
        print(f"coverage not used: {res['coverage']['reason']}", file=sys.stderr)
    names = {f.id: f"{f.function_name} in {rel(f.file_path)}:{f.start_line}" for f in functions}
    res["unmapped"] = [names.get(u, u) for u in res["unmapped"]]
    ids = sorted({t["node_id"] for t in res["tests"]})
    broken = failed_files(failed, root)
    if broken:  # the graph has holes: no selection from it can be trusted
        res["failed_files"] = broken
        res["run_all"] = True
        if args.format in ("pytest", "list"):  # stdout is consumed by scripts
            print("\n".join(_failed_lines(broken)), file=sys.stderr)
    if args.format == "json":
        print(json.dumps(res, indent=2))
    elif args.format in ("pytest", "list") and res["run_all"] and args.fail_safe:
        print("ALL")  # an unmapped change with no tests: be conservative, run everything
    elif args.format == "pytest":
        print(" ".join(ids))
    elif args.format == "list":
        print("\n".join(ids))
    else:
        print(f"Tests that exercise the {len(files)} file(s) changed vs {args.base}.")
        print("Run only these to save CI time; anything listed as 'no test' needs a new test.")
        only = {t["node_id"] for t in res["tests"] if t["sources"] == ["coverage"]}
        lines = [f"  test: {i}" + ("  (coverage)" if i in only else "") for i in ids] or [
            "  no tests reach the changed code."
        ]
        lines += [f"  no test: {u} — no test is known to cover it." for u in res["unmapped"]]
        print("\n".join(lines))
        if broken:
            print("\n".join(_failed_lines(broken)))
            print("Run the full suite: the selection above is incomplete.")
        elif res["run_all"]:
            why = res["reason"] or "Some changed code has no tests at all"
            print(f"{why}: run the full suite to be safe.")
    return EXIT_ERROR if broken else EXIT_OK


# --------------------------------------------------------------------------- entry
def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="axiom", description="AXIOM code intelligence")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Validate config, migrate, start the backend")
    p_serve.add_argument("--host", default=None, help="default: AXIOM_HOST (127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=None, help="default: AXIOM_PORT (8000)")
    p_serve.add_argument("--log-level", default="info")
    p_serve.add_argument("--reload", action="store_true", help="Auto-reload (development)")
    p_serve.set_defaults(func=cmd_serve)

    p_mig = sub.add_parser("migrate", help="Apply database migrations")
    p_mig.set_defaults(func=cmd_migrate)

    p_user = sub.add_parser("user", help="Manage password logins")
    user_sub = p_user.add_subparsers(dest="user_command", required=True)
    # no abbreviations: `--password X` must not pass for `--password-stdin`
    p_add = user_sub.add_parser("add", help="Create a user", allow_abbrev=False)
    p_add.add_argument("--email", required=True)
    p_add.add_argument("--username", help="default: the part of the email before @")
    p_add.add_argument("--role", choices=["admin", "developer"], help="default: developer")
    p_add.add_argument("--password-stdin", action="store_true", help="Read the password from stdin")
    p_add.add_argument("--reset-password", action="store_true", help="Change a user's password")
    p_add.set_defaults(func=cmd_user)
    user_sub.add_parser("list", help="List users").set_defaults(func=cmd_user)

    p_tr = sub.add_parser(
        "trace",
        help="Start the eBPF runtime tracer (asks for sudo)",
        description="Start the eBPF runtime tracer as root, through sudo.",
        epilog="Trust assumption: root runs this Python environment and the AXIOM code in it. "
        "Anything that can write to them (any process of your user, for a venv in your home) "
        "gets root at the next `axiom trace`. Use it only on a machine where your user is "
        "already trusted with sudo, or install AXIOM in a root-owned environment.",
    )
    p_tr.add_argument("--comm", action="append", default=[], help="Trace only this process name")
    p_tr.add_argument("--stop", action="store_true", help="Stop the running tracer")
    p_tr.set_defaults(func=cmd_trace)

    p_chk = sub.add_parser("check", help="Offline risk gate (no server, no DB)")
    p_chk.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_chk.add_argument("--base", default=None, help="Only gate code changed vs this git ref")
    p_chk.add_argument("--threshold", type=float, default=0.7, help="Fail at risk >= this")
    p_chk.add_argument("--format", choices=["text", "json", "sarif", "github"], default="text")
    p_chk.add_argument("--fail-on-new", action="store_true", help="Also fail on verified patches")
    p_chk.add_argument("--sarif", default="", help="Also write SARIF 2.1.0 to this file")
    p_chk.add_argument("--json", default="", help="Also write the JSON report to this file")
    p_chk.add_argument(
        "--include-tests",
        action="store_true",
        help="Also analyze test, fixture and example/docs/demo/benchmark code",
    )
    p_chk.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                       help="Skip paths matching GLOB (relative to root; repeatable)")  # fmt: skip
    p_chk.add_argument("--top", type=int, default=10, help="Rows in the text report")
    p_chk.add_argument("--all", action="store_true", help="Also list rows with no signals")
    p_chk.add_argument("--include-guessed", action="store_true", help=_GUESSED_HELP)
    _add_scan_flags(p_chk)
    p_chk.set_defaults(func=cmd_check)

    p_an = sub.add_parser("analyze", help="Analyze a project (never fails the build)")
    p_an.add_argument("path", help="Path to the project root")
    p_an.add_argument("--threshold", type=float, default=0.7)
    p_an.add_argument("--top", type=int, default=15, help="How many top-risk functions to print")
    p_an.add_argument("--json", default="", help="Also write the JSON report to this file")
    _add_scan_flags(p_an)
    p_an.set_defaults(func=cmd_analyze)

    p_se = sub.add_parser("search", help="Find functions by plain-language description")
    p_se.add_argument("query", help="What the code does, in words")
    p_se.add_argument("--path", default=".", help="Project root (default: .)")
    p_se.add_argument("-k", type=int, default=10, help="Results to print (1-50)")
    p_se.set_defaults(func=cmd_search)

    p_ins = sub.add_parser("insights", help="Dead code, cycles, hotspots, duplicates")
    p_ins.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_ins.add_argument("--format", choices=["text", "json", "sarif"], default="text")
    p_ins.add_argument("--only", default=None, help=f"Comma list of: {', '.join(SECTIONS)}")
    p_ins.add_argument("--include-tests", action="store_true", help="Also report test/example code")
    p_ins.add_argument("--include-guessed", action="store_true", help=_GUESSED_HELP)
    _add_scan_flags(p_ins)
    p_ins.set_defaults(func=cmd_insights)

    p_dc = sub.add_parser("deadcode", help="Functions and files nothing uses")
    p_dc.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_dc.add_argument("--min-confidence", choices=list(_CONF), default="medium")
    p_dc.add_argument("--format", choices=["text", "json"], default="text")
    p_dc.add_argument("--include-tests", action="store_true", help="Also report test/example code")
    p_dc.set_defaults(func=cmd_deadcode)

    p_imp = sub.add_parser("impact", help="Tests that exercise code changed vs a git ref")
    p_imp.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_imp.add_argument("--base", help="Git ref to diff against")
    p_imp.add_argument(
        "--coverage", metavar="PATH", help="coverage.py data file (default: .coverage in PATH)"
    )
    p_imp.add_argument(
        "--record-coverage",
        action="store_true",
        help="Run the test command given after `--` and tie its coverage data to HEAD",
    )
    p_imp.add_argument("--format", choices=["text", "json", "pytest", "list"], default="text")
    p_imp.add_argument(
        "--fail-safe", action="store_true", help="Print ALL when a change has no test"
    )
    p_imp.add_argument(
        "--mode",
        choices=["safe", "fast"],
        default="safe",
        help="safe (default): never drop an affected test. fast: narrow with recorded coverage",
    )
    _add_scan_flags(p_imp)
    p_imp.set_defaults(func=cmd_impact)

    p_rec = sub.add_parser(
        "record", help="Run the tests given after `--`; the blast radius then uses the calls seen"
    )
    p_rec.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_rec.set_defaults(func=cmd_record)

    p_brk = sub.add_parser(
        "break", help="Make one function fail in a copy of the project and see what fails with it"
    )
    p_brk.add_argument(
        "function",
        help="path/to/file.py::Class.method, path/to/file.py:LINE, or a name only one has",
    )
    p_brk.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_brk.add_argument("--format", choices=["text", "json"], default="text")
    p_brk.set_defaults(func=cmd_break)

    p_ver = sub.add_parser("version", help="Print version")
    p_ver.set_defaults(func=lambda _a: (print(f"AXIOM {__version__}"), 0)[1])

    argv = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if argv[:1] in (["impact"], ["record"], ["break"]) and "--" in argv:  # the test command
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1 :]
    args = parser.parse_args(argv)
    args.test_command = command
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
