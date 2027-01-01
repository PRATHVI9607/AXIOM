"""JS/TS module resolution: which project file a `require`/`import` specifier loads."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
# a published path with no file behind it in a checkout was built from one of these
_BUILT = ("dist", "distribution", "build", "lib", "out")
_SOURCE = ("src", "source", "lib", "")


def project_root(paths: Iterable[str]) -> Path:
    """The repository (or outermost package) holding `paths`."""
    folders = [Path(p).parent for p in paths]
    common = folders[0]
    for folder in folders:
        while not folder.is_relative_to(common):
            common = common.parent
    best = common
    for d in (common, *common.parents):
        if (d / "package.json").is_file():
            best = d
        if (d / ".git").exists():
            return d
    return best


def _manifest(folder: Path) -> dict[str, Any]:
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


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


class Resolver:
    """Resolves specifiers to files under `root`; anything else is an external module."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.cache: dict[tuple[Path, str], Path | None] = {}
        self._packages: dict[str, Path] | None = None

    def resolve(self, spec: str, importer: Path) -> Path | None:
        key = (importer.parent, spec)
        if key not in self.cache:
            if spec.startswith((".", "/")):
                found = self._path(importer.parent / spec)
            else:
                found = self._bare(spec)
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
        if path.name not in ("", "..") and (found := self._file(path)):
            return found
        if not path.is_dir() or depth > 3:
            return None
        if found := self._entry(path, "", depth):
            return found
        return self._file(path / "index")

    def _entry(self, folder: Path, sub: str, depth: int = 0) -> Path | None:
        data = _manifest(folder)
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
            todo = [(self.root, 0)]
            while todo:
                folder, depth = todo.pop()
                name = _manifest(folder).get("name")
                if isinstance(name, str):
                    self._packages.setdefault(name, folder)
                if depth < 3:
                    todo += [
                        (d, depth + 1)
                        for d in folder.iterdir()
                        if d.is_dir() and d.name != "node_modules" and not d.name.startswith(".")
                    ]
        return self._packages
