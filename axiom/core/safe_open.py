"""Race-free reads of files beneath a project root (no check-then-open on a path name).

In-root symlinks are allowed, matching `resolve_in_project`: the link is resolved, the target is
checked against the root, and the target is then opened with symlinks refused. A link swapped in
after that check therefore fails to open instead of being followed. The root itself must be
canonical (as stored for projects); a symlink anywhere in it is refused.

Hardlinks are not covered: a hardlink inside the root to a file outside it is an ordinary file
here. Multi-user hosts must keep `fs.protected_hardlinks=1`, which stops a user from linking
a file they do not own.
"""

from __future__ import annotations

import ctypes
import errno
import os
import stat
import sys
import weakref
from collections.abc import Iterator
from types import TracebackType

_SYS_OPENAT2 = 437  # the same number on every Linux architecture
_RESOLVE = 0x02 | 0x04 | 0x08  # NO_MAGICLINKS | NO_SYMLINKS | BENEATH
_NO_OPENAT2 = (errno.ENOSYS, errno.EPERM, errno.EINVAL)  # old kernel or seccomp filter

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = (
    getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY))
    | getattr(os, "O_DIRECTORY", 0)
    | _NOFOLLOW
    | _CLOEXEC
)
# O_NONBLOCK: opening a FIFO must not hang before the regular-file check rejects it.
_FILE_FLAGS = (
    os.O_RDONLY | _NOFOLLOW | _CLOEXEC | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
)


# loaded once: CDLL per call costs more than the syscall
_syscall = ctypes.CDLL(None, use_errno=True).syscall if sys.platform == "linux" else None


class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64)]


def _openat2(dirfd: int, path: str, flags: int) -> int:
    """openat2(2) beneath `dirfd` with every symlink refused."""
    if _syscall is None:
        raise OSError(errno.ENOSYS, "openat2 is Linux only")
    how = _OpenHow(flags, 0, _RESOLVE)
    fd = _syscall(
        ctypes.c_long(_SYS_OPENAT2),
        ctypes.c_int(dirfd),
        ctypes.c_char_p(os.fsencode(path)),
        ctypes.byref(how),
        ctypes.c_size_t(ctypes.sizeof(how)),
    )
    if fd < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), path)
    return int(fd)


def _open_nosymlinks(dirfd: int, rel: str, flags: int) -> int:
    """Open `rel` (no `..`) under `dirfd`; fails if any component is a symlink."""
    try:
        return _openat2(dirfd, rel, flags)
    except OSError as exc:
        if exc.errno not in _NO_OPENAT2:
            raise
    *parents, name = rel.split("/")
    fd = os.dup(dirfd)
    try:
        for part in parents:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return os.open(name, flags, dir_fd=fd)
    finally:
        os.close(fd)


def _escapes(rel: str) -> PermissionError:
    return PermissionError(errno.EACCES, "Path escapes the project root", rel)


def _relative_target(root: str, rel: str) -> str:
    """Symlink-free form of `rel`, relative to `root`; PermissionError if it leaves the root."""
    target = os.path.relpath(os.path.realpath(os.path.join(root, rel)), root)
    if target == os.pardir or target.startswith(os.pardir + os.sep):
        raise _escapes(rel)
    return target


if sys.platform == "win32":  # no dir_fd: open, then ask the handle where it really landed

    def _open_windows(root: str, rel: str) -> int:
        import msvcrt

        fd = os.open(os.path.join(root, rel), _FILE_FLAGS)
        buf = ctypes.create_unicode_buffer(32768)
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
        ctypes.windll.kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        final = os.path.normcase(buf.value.removeprefix("\\\\?\\"))
        if not final.startswith(os.path.normcase(os.path.join(root, ""))):
            os.close(fd)
            raise _escapes(rel)
        return fd


class ProjectDir:
    """A project root held open once; every file is opened relative to that descriptor.

    The descriptor closes on `with` exit or when the last reference drops, so worker threads
    still holding the object never see its number reused.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = os.path.abspath(root)
        self._fd = -1
        if sys.platform != "win32":
            top = os.open("/", _DIR_FLAGS)
            try:
                self._fd = _open_nosymlinks(top, self.root.lstrip("/") or ".", _DIR_FLAGS)
            finally:
                os.close(top)
        self._close = weakref.finalize(self, os.close, self._fd) if self._fd >= 0 else None

    def __enter__(self) -> ProjectDir:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._close:
            self._close()

    def walk(self) -> Iterator[tuple[str, list[str], list[str], int | None]]:
        """`os.walk` of the held root, following no links, as (dir, dirs, files, dir fd).

        `dir` is relative to the root ('' for the root itself). The fd is valid until the next
        step; it is None on Windows, which walks by path.
        """
        if sys.platform == "win32":
            for path, dirs, files in os.walk(self.root):
                rel = os.path.relpath(path, self.root).replace(os.sep, "/")
                yield "" if rel == "." else rel, dirs, files, None
        else:
            for path, dirs, files, fd in os.fwalk(".", dir_fd=self._fd):
                yield path[2:], dirs, files, fd

    def open(self, rel: str) -> int:
        """Read-only descriptor for the regular file `rel`; OSError for anything else."""
        if os.path.isabs(rel) or os.pardir in rel.replace(os.sep, "/").split("/"):
            raise _escapes(rel)
        if sys.platform == "win32":
            fd = _open_windows(self.root, rel)
        else:
            try:
                fd = _open_nosymlinks(self._fd, rel, _FILE_FLAGS)
            except OSError as exc:  # ENOTDIR: the fallback's answer for a linked directory
                if exc.errno not in (errno.ELOOP, errno.ENOTDIR):
                    raise
                fd = _open_nosymlinks(self._fd, _relative_target(self.root, rel), _FILE_FLAGS)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(errno.EINVAL, "Not a regular file", rel)
        return fd

    def read(self, rel: str, max_bytes: int) -> bytes:
        """Bytes of the file `rel`; OSError with errno EFBIG above `max_bytes`."""
        with os.fdopen(self.open(rel), "rb") as fh:
            data = b"" if os.fstat(fh.fileno()).st_size > max_bytes else fh.read(max_bytes + 1)
            if len(data) > max_bytes or os.fstat(fh.fileno()).st_size > max_bytes:
                raise OSError(errno.EFBIG, "File too large", rel)
            return data

    def read_text(self, path: str, max_bytes: int) -> str:
        """Source text of `path` (absolute or relative to the root), with `\n` line ends."""
        rel = os.path.relpath(path, self.root) if os.path.isabs(path) else path
        text = self.read(rel, max_bytes).decode("utf-8", errors="replace")
        return text.replace("\r\n", "\n").replace("\r", "\n")


def read_beneath(root: str | os.PathLike[str], rel: str, max_bytes: int) -> bytes:
    """One-off `ProjectDir(root).read(rel, max_bytes)`."""
    with ProjectDir(root) as project:
        return project.read(rel, max_bytes)
