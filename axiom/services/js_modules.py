"""JS/TS module resolution: which project file a `require`/`import` specifier loads."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from axiom.core.safe_open import ProjectDir

MAX_MANIFEST = 1_000_000
EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
# a published path with no file behind it in a checkout was built from one of these
_BUILT = ("dist", "distribution", "build", "lib", "out")
_SOURCE = ("src", "source", "lib", "")


def _leaves(entry: Any) -> Iterator[str]:
    """Targets of one `exports` value, source conditions first and declarations last."""
    if isinstance(entry, str):
        yield entry
    elif isinstance(entry, list):
        for item in entry:
            yield from _leaves(item)
    elif isinstance(entry, dict):
        order = sorted(entry, key=lambda k: ("source" not in k, k == "types"))
        for key in order:
            yield from _leaves(entry[key])


def _exported(exports: Any, sub: str) -> Iterator[str]:
    """Targets of subpath `sub` ('' = the package itself) in an `exports` map."""
    if not isinstance(exports, dict) or not any(k.startswith(".") for k in exports):
        if not sub:
            yield from _leaves(exports)
        return
    wanted = f"./{sub}" if sub else "."
    if wanted in exports:
        yield from _leaves(exports[wanted])
        return
    for key, value in exports.items():
        head, star, tail = key.partition("*")
        if star and wanted.startswith(head) and wanted.endswith(tail):
            part = wanted[len(head) : len(wanted) - len(tail)]
            yield from (leaf.replace("*", part) for leaf in _leaves(value))


def program_stamp(root: str) -> str:
    """Changes whenever a file the analysis of `root` may read does: sources, also those without
    functions (a barrel `index.js`), and manifests."""
    out = hashlib.sha256()
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != "node_modules" and d[0] != ".")
        for name in sorted(files):
            if name == "package.json" or name.endswith(EXTENSIONS):
                path = os.path.join(folder, name)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                seen = (path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
                out.update(repr(seen).encode())
    return out.hexdigest()


class Resolver:
    """Resolves specifiers to files under `root`; anything else is an external module."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self._dir: ProjectDir | None
        try:
            self._dir = ProjectDir(self.root)  # every read stays beneath it, links included
        except OSError:  # functions parsed from text: there are no files to follow
            self._dir = None
        self._manifests: dict[Path, dict[str, Any]] = {}
        self.cache: dict[tuple[Path, str], Path | None] = {}
        self._packages: dict[str, Path] | None = None

    def read(self, path: Path, max_bytes: int) -> bytes:
        """Bytes of a project file; OSError when it is outside the root, special or too big."""
        if self._dir is None:
            raise FileNotFoundError(path)
        return self._dir.read(os.path.relpath(path, self.root), max_bytes)

    def _manifest(self, folder: Path) -> dict[str, Any]:
        if folder not in self._manifests:
            data = None
            try:
                data = json.loads(self.read(folder / "package.json", MAX_MANIFEST))
            except (OSError, ValueError, RecursionError):
                pass  # none, or not one we can use: the package has no declared entry
            self._manifests[folder] = data if isinstance(data, dict) else {}
        return self._manifests[folder]

    def resolve(self, spec: str, importer: Path) -> Path | None:
        key = (importer.parent, spec)
        if key not in self.cache:
            inside = spec.startswith(".")
            found = self._path(importer.parent / spec) if inside else self._bare(spec)
            if found is not None:
                found = found.resolve()
                if not found.is_relative_to(self.root) or "node_modules" in found.parts:
                    found = None
            self.cache[key] = found
        return self.cache[key]

    def _file(self, path: Path) -> Path | None:
        if path.suffix in EXTENSIONS and path.is_file():
            return path
        if path.suffix in (".js", ".jsx", ".mjs", ".cjs"):  # TypeScript's ESM spelling
            for ext in EXTENSIONS:
                if (other := path.with_suffix(ext)).is_file():
                    return other
        for ext in EXTENSIONS:
            if (other := path.parent / (path.name + ext)).is_file():
                return other
        return None

    def _path(self, path: Path, depth: int = 0) -> Path | None:
        path = Path(os.path.normpath(path))
        if "\0" in str(path) or not path.is_relative_to(self.root):
            return None
        if found := self._file(path):
            return found
        if not path.is_dir() or depth > 3:
            return None
        if found := self._entry(path, "", depth):
            return found
        return self._file(path / "index")

    def _entry(self, folder: Path, sub: str, depth: int = 0) -> Path | None:
        data = self._manifest(folder)
        targets = list(_exported(data.get("exports"), sub))
        if not sub:
            targets += [
                v for k in ("source", "module", "main") if isinstance(v := data.get(k), str)
            ]
        for target in targets:
            path = folder / target
            if path != folder and (found := self._path(path, depth + 1)):
                return found
        for target in targets:  # not built: find the source it is built from
            parts = Path(target).parts
            if len(parts) > 1 and parts[0] in _BUILT:
                rest = Path(*parts[1:])
                name = rest.name.split(".")[0]
                for source in _SOURCE:
                    if found := self._file(folder / source / rest.parent / name):
                        return found
        return None

    def _bare(self, spec: str) -> Path | None:
        """A package of this repository (itself or a workspace), else a tsconfig-style `@/x`."""
        parts = spec.split("/")
        name = "/".join(parts[: 2 if spec.startswith("@") else 1])
        folder = self.packages().get(name)
        if folder is None:
            return None
        sub = spec[len(name) + 1 :]
        if found := self._entry(folder, sub):
            return found
        if sub:
            return self._path(folder / sub) or self._path(folder / "src" / sub)
        return self._file(folder / "index") or self._file(folder / "src" / "index")

    def packages(self) -> dict[str, Path]:
        """Name -> directory of every package.json in the repository."""
        if self._packages is None:
            self._packages = {}
            for folder, dirs, files in os.walk(self.root):  # follows no link, skips unreadable
                here = Path(folder)
                depth = len(here.relative_to(self.root).parts)
                dirs[:] = sorted(
                    d for d in dirs if depth < 3 and d != "node_modules" and d[0] != "."
                )
                name = self._manifest(here).get("name") if "package.json" in files else None
                if isinstance(name, str):
                    self._packages.setdefault(name, here)
        return self._packages
