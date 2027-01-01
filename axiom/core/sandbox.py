"""Linux Landlock sandbox: run a function so that it can read only what it is given, and write
nothing. The restriction is per thread and inherited by the processes that thread starts."""

from __future__ import annotations

import contextvars
import ctypes
import functools
import os
import shutil
import stat
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import NamedTuple, TypeVar

import axiom

T = TypeVar("T")

# the same numbers on every architecture
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_EXECUTE, _WRITE_FILE, _READ_FILE, _READ_DIR = 1, 2, 4, 8
_READ = _EXECUTE | _READ_FILE | _READ_DIR
_FILE_ONLY = _EXECUTE | _WRITE_FILE | _READ_FILE  # rights a rule on a non-directory may carry


class SandboxError(OSError):
    """The sandbox could not be set up; nothing ran."""


class PathChanged(RuntimeError):
    """A path to be granted is no longer what was checked."""


class _RulesetAttr(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in ("fs", "net", "scoped")]


class _Rights(NamedTuple):
    fs: int
    net: int
    scoped: int


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


@functools.cache
def _libc() -> ctypes.CDLL:
    lib = ctypes.CDLL(None, use_errno=True)
    lib.syscall.restype = ctypes.c_long
    return lib


def _syscall(number: int, *args: object) -> int:
    result: int = _libc().syscall(ctypes.c_long(number), *args)
    if result < 0:
        err = ctypes.get_errno()
        raise OSError(err, f"Landlock syscall {number}: {os.strerror(err)}")
    return result


@functools.cache
def _abi() -> int:
    """Landlock ABI version of the running kernel; 0 when it cannot be used."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        return _syscall(
            _CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(_RULESET_VERSION)
        )
    except (OSError, AttributeError):  # old kernel, LSM disabled, or filtered by seccomp
        return 0


def abi() -> int:
    """The Landlock ABI version usable here, 0 for none."""
    return _abi()


def available() -> bool:
    """True if `run_sandboxed` can confine a thread on this system."""
    return _abi() > 0


def _create_ruleset(attr: _RulesetAttr) -> int:
    # kernels with a shorter struct accept this one as long as the fields they lack are zero
    return _syscall(
        _CREATE_RULESET,
        ctypes.byref(attr),
        ctypes.c_size_t(ctypes.sizeof(attr)),
        ctypes.c_uint32(0),
    )


def _known(field: str, bit: int) -> bool:
    """True if the running kernel accepts `bit` of the ruleset field `field`."""
    attr = _RulesetAttr()
    setattr(attr, field, 1 << bit)
    try:
        os.close(_create_ruleset(attr))
    except OSError:
        return False
    return True


@functools.cache
def _rights() -> _Rights:
    """Every access right and scope this kernel can restrict, found by asking it bit by bit."""
    return _Rights(*(sum(1 << b for b in range(64) if _known(f, b)) for f in _Rights._fields))


def _system_paths() -> Iterator[Path]:
    """What Python and git need to run: code and libraries, never data."""
    yield from map(Path, ("/usr", "/lib", "/lib64", "/bin", "/sbin"))
    yield from map(Path, (sys.prefix, sys.base_prefix))
    yield Path(axiom.__file__).parent
    if found := shutil.which("git"):
        git = Path(found).resolve()
        yield git
        prefix = git.parent.parent
        if prefix not in (Path("/"), Path.home()):
            yield from (prefix / d for d in ("bin", "lib", "libexec", "share"))
    yield from map(Path, ("/etc/gitconfig", "/etc/ld.so.cache", "/etc/localtime"))
    # the server account's own git settings, safe.directory among them
    yield Path.home() / ".gitconfig"
    yield Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "git"


def _allow(
    ruleset: int, path: Path, access: int, exact: bool = False, regular: bool = False
) -> None:
    """Grant `access` beneath `path`. With `exact`, only if `path` still is that very path:
    a link put anywhere along it since it was checked raises PathChanged. With `regular`, only
    if it is a regular file: a rule on a directory would cover everything beneath it."""
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError as exc:
        if exact:
            raise PathChanged(f"cannot open {path}: {exc}") from exc
        return  # a system path absent here: nothing to allow
    try:
        if exact and os.readlink(f"/proc/self/fd/{fd}") != str(path):
            raise PathChanged(f"{path} now leads elsewhere")
        mode = os.fstat(fd).st_mode
        if regular and not stat.S_ISREG(mode):
            raise PathChanged(f"{path} is not a regular file")
        if not stat.S_ISDIR(mode):
            access &= _FILE_ONLY
        rule = _PathBeneathAttr(access, fd)
        _syscall(
            _ADD_RULE,
            ctypes.c_int(ruleset),
            ctypes.c_int(_RULE_PATH_BENEATH),
            ctypes.byref(rule),
            ctypes.c_uint32(0),
        )
    finally:
        os.close(fd)


def _restrict_current_thread(read: Sequence[Path], files: Sequence[Path]) -> None:
    attr = _RulesetAttr(*_rights())  # everything handled, and no network rule: all denied
    ruleset = _create_ruleset(attr)
    try:
        for path in _system_paths():
            _allow(ruleset, path, _READ)
        for path in read:
            _allow(ruleset, path, _READ, exact=True)
        for path in files:
            _allow(ruleset, path, _READ_FILE, exact=True, regular=True)
        _allow(ruleset, Path(os.devnull), _READ_FILE | _WRITE_FILE)
        _allow(ruleset, Path("/dev/urandom"), _READ_FILE)
        # list, never read: a child closes its descriptors from /proc/self/fd. Without it CPython
        # closes every number up to RLIMIT_NOFILE, half a second per git call.
        _allow(ruleset, Path("/proc"), _READ_DIR)
        if _libc().prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS) failed")
        _syscall(_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0))
    finally:
        os.close(ruleset)


def run_sandboxed(fn: Callable[[], T], read: Sequence[Path], files: Sequence[Path] = ()) -> T:
    """`fn()` in a fresh thread that may read only `read`, `files` and system code, write
    nothing, and open no network connection or socket outside itself.

    `read` and `files` (regular files, each granted alone) must hold resolved paths, as checked
    by the caller: PathChanged if one no longer is.
    The thread is never reused, because a restriction cannot be lifted. Raises SandboxError if
    the sandbox cannot be set up: `fn` never runs unconfined.
    """
    result: list[T] = []
    error: list[BaseException] = []
    context = contextvars.copy_context()

    def target() -> None:
        try:
            try:
                _restrict_current_thread(read, files)
            except OSError as exc:
                raise SandboxError(exc.errno, f"cannot sandbox: {exc}") from exc
            result.append(context.run(fn))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller's thread
            error.append(exc)

    thread = threading.Thread(target=target, name="axiom-sandbox")
    thread.start()
    thread.join()
    if error:
        raise error[0]
    return result[0]
