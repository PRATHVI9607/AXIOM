"""Maps import strings to project files: relative anchors, tsconfig aliases, go.mod, Cargo."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

# File stems that stand for their directory, per extension (a Python `mod.py` is just a module).
_PACKAGE_FILES = {
    "py": ("__init__",),
    "pyi": ("__init__",),
    "rs": ("mod",),
    **{ext: ("index",) for ext in ("js", "jsx", "mjs", "cjs", "ts", "tsx")},
}
_JS = ("javascript", "typescript")
# JSONC: keep strings, drop comments
_JSONC = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.S)


def file_segs(path: str) -> tuple[list[str], list[str]]:
    """Dotted segments of a file stem and of its directory ('a/b/c.py' -> [a,b,c], [a,b])."""
    parts = [p for p in re.split(r"[/\\]", path) if p]
    if parts:
        parts[-1] = parts[-1].rsplit(".", 1)[0]
    ext = path.rsplit(".", 1)[-1]
    stem = parts[:-1] if parts and parts[-1] in _PACKAGE_FILES.get(ext, ()) else parts
    return stem, parts[:-1]


def module_match(segs: list[str], module: str, lang: str) -> bool:
    """True if the dotted `module` plausibly names a file/dir with these path segments.

    Python and Java module names are paths, so every segment must match. The others reach
    this only for specifiers with no project anchor, where only the last two count.
    """
    m = module.split(".")
    k = min(len(m), len(segs))
    if lang not in ("python", "java"):
        k = min(k, 2)
    return k > 0 and segs[-k:] == m[-k:]


def split_target(target: str) -> tuple[str, str]:
    """('module', 'name') of an import target; the dots of a relative one stay on the module."""
    rest = target.lstrip(".")
    dots = target[: len(target) - len(rest)]
    module, _, name = rest.rpartition(".")
    return dots + module, name


def _js_dotted(spec: str) -> str:
    """A tsconfig path or alias in the dotted form `ParsedFunction.imports` uses."""
    return ".".join(s for s in re.split(r"[/\\]", spec) if s and s not in (".", ".."))


def _load_json(path: Path) -> dict[str, object]:
    try:
        text = _JSONC.sub(lambda m: m.group(1) or "", path.read_text(encoding="utf-8"))
        data = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _ts_aliases(config: Path, depth: int = 0) -> tuple[Path | None, list[tuple[str, Path]]]:
    """(baseUrl, [(alias, target)]) of a tsconfig/jsconfig, following `extends` and Vite-style
    `references`. A trailing '*' marks a prefix alias."""
    data = _load_json(config)
    opts = data.get("compilerOptions")
    opts = opts if isinstance(opts, dict) else {}
    base = config.parent / opts["baseUrl"] if isinstance(opts.get("baseUrl"), str) else None
    aliases: list[tuple[str, Path]] = []
    paths = opts.get("paths")
    for key, targets in (paths if isinstance(paths, dict) else {}).items():
        if isinstance(targets, list) and targets and isinstance(targets[0], str):
            aliases.append((key, (base or config.parent) / targets[0].rstrip("*")))
    refs = data.get("references")
    parents = [data.get("extends")] + [
        r.get("path") for r in (refs if isinstance(refs, list) else []) if isinstance(r, dict)
    ]
    for ref in parents:
        if depth < 3 and isinstance(ref, str) and ref.startswith("."):
            other = config.parent / ref
            other = other / "tsconfig.json" if other.is_dir() else other
            other_base, more = _ts_aliases(other, depth + 1)
            base, aliases = base or other_base, aliases + more
    return base, aliases


class ModuleIndex:
    """Which project files an import string in a given file can mean."""

    def __init__(self, paths: Iterable[str]) -> None:
        self.segs = {p: file_segs(p) for p in paths}
        self.stems: dict[str, set[str]] = {}  # dotted stem -> files
        self.dirs: dict[str, set[str]] = {}  # dotted directory -> files directly in it
        # last one / last two segments of each stem and directory -> files
        self.tails: dict[tuple[str, ...], set[str]] = {}
        for path, (stem, directory) in self.segs.items():
            self.stems.setdefault(".".join(stem), set()).add(path)
            self.dirs.setdefault(".".join(directory), set()).add(path)
            for parts in (stem, directory):
                if parts:
                    self.tails.setdefault(tuple(parts[-2:]), set()).add(path)
                    if len(parts) > 1:
                        self.tails.setdefault(("", parts[-1]), set()).add(path)
        self._cache: dict[tuple[str, str, str], set[str]] = {}
        self._configs: dict[tuple[str, tuple[str, ...]], Path | None] = {}
        self._ts: dict[Path, tuple[Path | None, list[tuple[str, Path]]]] = {}
        self._go: dict[Path, str] = {}

    def files(self, module: str, lang: str, importer: str) -> set[str]:
        """Files the dotted `module`, written in file `importer`, can name."""
        # only relative and configured specifiers depend on who imports them
        where = importer if module[:1] == "." or lang in (*_JS, "go", "rust") else ""
        key = (module, lang, where)
        if key not in self._cache:
            self._cache[key] = self._find(module, lang, importer)
        return self._cache[key]

    def _find(self, module: str, lang: str, importer: str) -> set[str]:
        if module.startswith("."):
            rest = module.lstrip(".")
            up = len(module) - len(rest) - 1
            here = self.segs[importer][1]
            anchor = here[: max(len(here) - up, 0)]
            if lang in _JS and rest.split(".")[-1] == "index":
                rest = rest[: -len("index")].rstrip(".")
            return self._exact(".".join([*anchor, rest]).rstrip("."))
        if lang in _JS:
            return self._js_alias(module, importer)
        if lang == "go" and (found := self._go_package(module, importer)) is not None:
            return found
        anchored = lang == "rust" and module.split(".")[0] in ("crate", "self", "super")
        if anchored and (found := self._rust_path(module, importer)) is not None:
            return found
        return self._suffix(module, lang)

    def _exact(self, dotted: str) -> set[str]:
        """The module file, or the files of the package directory of that name."""
        return self.stems.get(dotted, set()) | self.dirs.get(dotted, set())

    def _suffix(self, module: str, lang: str) -> set[str]:
        m = tuple(module.split("."))
        found = self.tails.get(m[-2:], set()) | self.tails.get(m[-1:], set())
        if len(m) == 1:
            found |= self.tails.get(("", m[0]), set())
        return {p for p in found if any(module_match(s, module, lang) for s in self.segs[p])}

    def _nearest_file(self, importer: str, names: tuple[str, ...]) -> Path | None:
        """Closest config file above `importer`, not looking outside its repository."""
        folder = Path(importer).parent
        key = (str(folder), names)
        if key not in self._configs:
            found = None
            for d in (folder, *folder.parents) if folder.is_absolute() else ():
                found = next((d / n for n in names if (d / n).is_file()), None)
                if found or (d / ".git").exists():
                    break
            self._configs[key] = found
        return self._configs[key]

    def _js_alias(self, module: str, importer: str) -> set[str]:
        """A bare specifier: a tsconfig `paths` or `baseUrl` entry, else an external package."""
        config = self._nearest_file(importer, ("tsconfig.json", "jsconfig.json"))
        if config is None:
            return set()
        if config not in self._ts:
            self._ts[config] = _ts_aliases(config)
        base, aliases = self._ts[config]
        roots: list[tuple[Path, str]] = []
        for key, target in aliases:
            alias = _js_dotted(key.rstrip("*"))
            if key.endswith("*") and (module.startswith(alias + ".") or not alias):
                roots.append((target, module[len(alias) :].lstrip(".")))
            elif module == alias:
                roots.append((target, ""))
        if base is not None:
            roots.append((base, module))
        for root, rest in roots:
            stem = file_segs(str(root.resolve()) + "/_")[1]
            if found := self._exact(".".join([*stem, rest]).rstrip(".")):
                return found
        return set()

    def _go_package(self, module: str, importer: str) -> set[str] | None:
        """Files of an import under the go.mod module prefix; None without a go.mod."""
        gomod = self._nearest_file(importer, ("go.mod",))
        if gomod is None:
            return None
        if gomod not in self._go:
            try:
                m = re.search(r"^module\s+(\S+)", gomod.read_text(encoding="utf-8"), re.M)
            except OSError:
                m = None
            self._go[gomod] = _js_dotted(m.group(1).strip('"')) if m else ""
        prefix = self._go[gomod]
        if not prefix:
            return None
        if module != prefix and not module.startswith(prefix + "."):
            return set()  # standard library or a third-party module
        root = file_segs(str(gomod))[1]
        return self.dirs.get(
            ".".join([*root, module[len(prefix) :].lstrip(".")]).rstrip("."), set()
        )

    def _rust_path(self, module: str, importer: str) -> set[str] | None:
        """`crate::`/`self::`/`super::` anchored to the crate root or the module tree."""
        parts = module.split(".")
        stem, directory = self.segs[importer]
        name = Path(importer).name
        if parts[0] == "crate":
            if (base := self._crate_root(importer)) is None:
                return None
            rest = parts[1:]
            roots = {f"{'.'.join(base)}.{n}" for n in ("lib", "main")}
        else:
            # the module this file defines: `foo.rs` is dir/foo, mod/lib/main.rs is the dir
            base = directory if name in ("lib.rs", "main.rs") else stem
            rest = parts
            while rest and rest[0] in ("self", "super"):
                base = base[:-1] if rest[0] == "super" else base
                rest = rest[1:]
            roots = {f"{'.'.join(base)}.{n}" for n in ("lib", "main", "mod")}
        dotted = ".".join([*base, *rest])
        found = set(self.stems.get(dotted, set()))
        if not rest:  # items declared in the root file of the module itself
            found = found.union(*(self.stems.get(r, set()) for r in roots))
        if not found:  # a directory module, or an item it re-exports from a child file
            found = self.dirs.get(dotted, set())
        if not found and parts[0] == "super":
            found = {importer}  # `super::` inside an inline `mod tests` is this very file
        return found

    def _crate_root(self, importer: str) -> list[str] | None:
        """Segments of the crate's source directory: the closest one holding lib.rs/main.rs
        (Cargo allows any path), else `src/` beside Cargo.toml."""
        directory = self.segs[importer][1]
        for k in range(len(directory), 0, -1):
            stem = ".".join(directory[:k])
            if f"{stem}.lib" in self.stems or f"{stem}.main" in self.stems:
                return directory[:k]
        manifest = self._nearest_file(importer, ("Cargo.toml",))
        return None if manifest is None else [*file_segs(str(manifest))[1], "src"]
