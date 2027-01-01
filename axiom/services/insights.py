# Pure, deterministic code insights (dead code, cycles, hotspots, clones, test impact).
from __future__ import annotations

import ast
import builtins
import functools
import hashlib
import heapq
import logging
import os
import re
import sys
import textwrap
import zlib
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from graphlib import TopologicalSorter
from itertools import groupby
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import numpy as np

from axiom.core.safe_open import ProjectDir, read_beneath
from axiom.services.ast_service import ParsedFunction, collect_source_files
from axiom.services.gnn_service import IntentGraph, Use
from axiom.services.py_names import Names, imports_of, names_of, standard_base_calls, strings_of
from axiom.services.static_select import MayReach
from axiom.services.static_select import tarjan as _tarjan

if TYPE_CHECKING:  # imported when dead code runs: a plain scan never loads the fact store
    from axiom.facts.store import FactStore

logger = logging.getLogger(__name__)
_CONF_ORDER = {"high": 0, "medium": 1, "low": 2}
_JS = {"javascript", "typescript", "tsx", "jsx"}
_WORD = re.compile(r"[A-Za-z_$][\w$]*")
_MAX_FILE_BYTES = 2_000_000
MAX_IMPORT_FILES = 2000


# ───────────────────────── shared helpers ─────────────────────────
class _Files:
    """Cached, confined-by-caller file reader. Missing/unreadable files yield None."""

    def __init__(self, root: str | None) -> None:
        self.root = root
        self._text: dict[str, str | None] = {}
        self._rel: dict[str, str] = {}
        self._lines: dict[str, list[str]] = {}
        self._project: ProjectDir | None = None

    def resolve(self, path: str) -> str:
        if self.root and path and not os.path.isabs(path):
            return os.path.join(self.root, path)
        return path

    def text(self, path: str) -> str | None:
        if path not in self._text:
            val: str | None = None
            try:
                if path:
                    val = self._read(self.resolve(path)).decode("utf-8", errors="replace")
            except OSError:
                val = None
            self._text[path] = val
        return self._text[path]

    def _read(self, path: str) -> bytes:
        """Confined to the project root (the file's own directory when there is none)."""
        if self.root is None:
            folder, name = os.path.split(os.path.abspath(path))
            return read_beneath(folder, name, _MAX_FILE_BYTES)
        if self._project is None:
            self._project = ProjectDir(self.root)
        return self._project.read(os.path.relpath(path, self._project.root), _MAX_FILE_BYTES)

    def bare_sources(self, known: set[str]) -> dict[str, str]:
        """Text of every project source file with no parsed function (urls.py, settings, ...)."""
        if self.root is None:
            return {}
        seen = {os.path.abspath(self.resolve(p)) for p in known}
        out: dict[str, str] = {}
        for p in collect_source_files(self.root, canonical_root=True):
            if os.path.abspath(p) not in seen and (t := self.text(p)) is not None:
                out[p] = t
        return out

    def lines(self, path: str) -> list[str]:
        if path not in self._lines:
            t = self.text(path)
            self._lines[path] = t.splitlines() if t else []
        return self._lines[path]

    def rel(self, path: str) -> str:
        if path not in self._rel:
            val = path
            if self.root and os.path.isabs(path):
                try:
                    val = PurePosixPath(Path(path).relative_to(self.root)).as_posix()
                except ValueError:
                    pass
            self._rel[path] = val
        return self._rel[path]


def _arrays(
    graph: IntentGraph, include_guessed: bool = False
) -> tuple[list[str], np.ndarray, np.ndarray, np.ndarray]:
    """(ids, src, dst, weight): deduped, self-loop-free call edges between known nodes."""
    ids = list(graph.nodes)
    pos = {k: i for i, k in enumerate(ids)}
    n = len(ids)
    s, t, w = [], [], []
    for e in graph.call_edges(Use.METRICS, include_guessed=include_guessed, refs=False):
        a, b = pos.get(e.source), pos.get(e.target)
        if a is not None and b is not None and a != b:
            s.append(a)
            t.append(b)
            w.append(float(e.weight or 1.0))
    if not s:
        z = np.zeros(0, np.int64)
        return ids, z, z, np.zeros(0)
    key = np.array(s, np.int64) * n + np.array(t, np.int64)
    uk, inv = np.unique(key, return_inverse=True)
    wsum = np.bincount(inv, weights=np.array(w), minlength=len(uk))
    return ids, uk // n, uk % n, wsum


def _csr(n: int, src: np.ndarray, dst: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    order = np.argsort(src, kind="stable")
    ptr = np.zeros(n + 1, np.int64)
    np.cumsum(np.bincount(src, minlength=n), out=ptr[1:])
    return ptr, dst[order]


# ───────────────────────── dead code ─────────────────────────
_IGNORABLE_DECOS = {
    "staticmethod", "classmethod", "lru_cache", "cache", "wraps", "dataclass", "contextmanager",
    "asynccontextmanager", "cached_property", "functools.lru_cache", "functools.cache",
    "functools.wraps", "functools.cached_property", "contextlib.contextmanager", "property",
}  # fmt: skip
_ENTRY_DECO_TAILS = {
    "get", "post", "put", "delete", "patch", "head", "options", "route", "websocket", "command",
    "group", "callback", "fixture", "task", "shared_task", "on", "on_event", "listener", "hook",
    "abstractmethod", "override", "validator",
    "field_validator", "model_validator", "root_validator", "middleware", "exception_handler",
    "errorhandler", "before_request", "after_request", "tool", "register", "test", "mark",
    "parametrize", "overload", "app_template_filter", "context_processor",
}  # fmt: skip
_VENDORED = {"node_modules", "venv", "build", "dist", "__pycache__", "site-packages"}
_ENTRY_NAMES = {"main", "upgrade", "downgrade", "setUp", "tearDown", "setUpClass", "tearDownClass"}
_DECO = re.compile(r"^\s*(?:@|#\[)\s*([\w.:]+)")


_TEST_DIRS = {"tests", "test", "__tests__", "spec", "e2e"}
_TEST_FILE = re.compile(
    r"(^test_.*\.py|_test\.(py|go)|^conftest\.py|\.(test|spec)\.([cm]?[jt]s|[jt]sx)|Tests?\.java|_test\.rs)$"
)


def _is_test_file(path: str) -> bool:
    """Local test-path heuristic (axiom.cli imports this module, so it cannot be imported here)."""
    parts = path.replace("\\", "/").split("/")
    return any(d in _TEST_DIRS for d in parts[:-1]) or bool(_TEST_FILE.search(parts[-1]))


_DYN_PREFIX = re.compile(r"""["']([A-Za-z_]\w*)(?:%[sd]|\{)|["']([A-Za-z_]\w*)["']\s*\+""")


@functools.lru_cache(maxsize=8192)  # the same few bases repeat on every method of a class
def _base_head(b: str) -> str:
    return re.split(r"[\[<(]", b)[0].strip()


# Each pattern starts with a literal, so the engine skips to it instead of trying every character.
# a "#" inside a string starts no comment: strings are matched first and kept
_COMMENT_OR_STRING = re.compile(r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|#[^\n]*""")
_JS_NOISE = (("/*", re.compile(r"/\*[\s\S]*?\*/")), ("//", re.compile(r"//(?<![:\\]//)[^\n]*")))
_IMPORT_STMT = re.compile(
    r"\n[ \t]*(?:(?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+(?:\([^)]*\)|\{[^}]*\}|[^\n]*))"
)
_DUNDER_ALL = re.compile(r"__all__[^=\n]*=\s*[\[(]([^\])]*)")
_DEF_NAME = re.compile(
    r"\n[ \t]*(?:(?:export|default|pub|async)[ \t]+)*(?:def|class|function|func|fn)\b"
    r"[ \t]*\*?[ \t]*[A-Za-z_$][\w$]*"
)
_ACCESSOR = re.compile(r"\n[ \t]*@\w+\.(?:setter|getter|deleter)\b")  # a property names itself
_QUALIFIED = re.compile(r"\.([A-Za-z_]\w*)")
_ENTRY_POINT = re.compile(r"[\w.]+:([A-Za-z_]\w*)")
# Liveness runs over calls and values only (a new value-flow fact kind belongs here). `produces`
# and `consumes` (function -> artifact) never keep code alive: a function never called produces
# nothing.
_LIVENESS = ("calls", "refs")
_RUNTIME_COUNTS = ("file_access_count", "net_connect_count", "spawn_count", "priv_esc_count")


def _without_noise(code: str, python: bool) -> str:
    """`code` without comments and docstrings."""
    if not python:
        for marker, noise in _JS_NOISE:
            if marker in code:
                code = noise.sub(" ", code)
        return code
    for quote in ('"""', "'''"):
        if quote in code:  # split, not a lazy regex, which steps through every docstring
            parts = code.split(quote)
            if not len(parts) % 2:  # an unpaired quote stays as text
                parts[-2:] = [quote.join(parts[-2:])]
            code = " ".join(parts[::2])
    if "#" not in code:
        return code
    return _COMMENT_OR_STRING.sub(lambda m: " " if m[0][0] == "#" else m[0], code)


def _module_roots(
    functions: list[ParsedFunction], texts: dict[str, str], files: _Files
) -> Callable[[ParsedFunction], bool]:
    """Whether code outside every function uses (or exports) a function: it runs at import."""
    spans: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for f in functions:
        spans[f.file_path].append((f.start_line, f.end_line))
    used: dict[str, set[str]] = {}
    shared: set[str] = set()  # exported, or used by a module that imports or qualifies it
    for path, text in texts.items():
        if path not in spans and "def " in text and _is_test_file(files.rel(path)):
            continue  # the caller left the tests out: their bodies are not module-level code
        lines, done = text.split("\n"), 0
        outside: list[str] = []
        for first, last in sorted(spans.get(path, ())):
            outside += lines[done : max(first - 1, done)]
            done = max(done, last)
        outside += lines[done:]
        # the leading newline lets the statement patterns match the first line too
        code = _without_noise("\n" + "\n".join(outside), path.endswith(".py"))
        imported: set[str] = set()
        if "import" in code:
            found = _IMPORT_STMT.findall(code)
            imported = set(_WORD.findall(" ".join(found)))
            code = _IMPORT_STMT.sub(" ", code) if found else code
        code = _ACCESSOR.sub(" ", _DEF_NAME.sub(" ", code))  # stubs define, not use
        used[path] = set(_WORD.findall(code))
        shared |= used[path] & imported
        shared.update(_QUALIFIED.findall(code))
        if "__all__" in text:
            shared.update(_WORD.findall(" ".join(_DUNDER_ALL.findall(text))))
        if path.endswith("__init__.py"):
            shared |= imported
    if files.root:
        for name in ("pyproject.toml", "setup.cfg", "setup.py"):
            shared.update(_ENTRY_POINT.findall(files.text(name) or ""))
    return lambda f: f.function_name in shared or f.function_name in used.get(f.file_path, ())


def _covered_lines(root: str | None) -> dict[str, dict[int, Any]]:
    """Executed lines of a recording made by `axiom impact --record-coverage`, if there is one."""
    from axiom.services import coverage_select as cov  # it imports this module

    if not root:
        return {}
    data = Path(root) / cov.DATA_NAME
    sidecar = data.with_name(data.name + cov.SIDECAR_SUFFIX)
    try:
        if not sidecar.is_file() or data.stat().st_size > cov.MAX_DATA_BYTES:
            return {}
        if sidecar.stat().st_size > cov.MAX_SIDECAR_BYTES:
            return {}
        with cov.slot() as free:
            return cov.load(data.read_bytes(), sidecar.read_bytes()).lines if free else {}
    except (OSError, cov.CoverageUnusable) as exc:
        logger.info("dead code ignores the coverage recording: %s", exc)
        return {}


def _is_entry(fn: ParsedFunction, here: str, decos: list[str]) -> bool:
    """Called by something other than our code: framework, runtime, test runner or API user."""
    name, lang = fn.function_name, fn.language
    if name in _ENTRY_NAMES or (name.startswith("_") and name.endswith("_") and name != "_"):
        return True  # __len__, and _repr_html_ or _missing_, which a library calls by name
    if name.startswith(("test", "Test", "pytest_")):
        return True
    if os.path.basename(fn.file_path) in ("conftest.py", "__main__.py", "setup.py"):
        return True
    tails = {d.split(".")[-1] for d in decos}
    if tails & (_ENTRY_DECO_TAILS | {"Override", "Test", "Bean", "Get", "Post", "RequestMapping"}):
        return True
    accessors = {f"{name}.{kind}" for kind in ("setter", "getter", "deleter")}
    if not set(decos) <= _IGNORABLE_DECOS | accessors:  # registered by a decorator
        return True
    if "(" in name:  # a C macro that defines a handler: TRACEPOINT_PROBE(syscalls, sys_enter)
        return True
    if lang in _JS:
        if re.match(
            r"\s*[(!+~]|\s*void\b", here
        ):  # (function name() {...})(): runs where it stands
            return True
        callback = (
            rf"(?:\.\s*{re.escape(name)}\s*=(?!=)|(?:^|[{{,])\s*['\"]?{re.escape(name)}['\"]?\s*:)"
        )
        return bool(re.match(r"\s*export\b", here) or re.search(callback, here))
    if lang == "go":
        return name == "init" or name[:1].isupper()
    if lang == "java":
        return "public" in here
    if lang == "rust":
        return here.lstrip().startswith("pub")
    return False


def _is_private(fn: ParsedFunction, here: str) -> bool:
    """Whether an unmentioned function can be called dead with confidence. A public method goes
    wherever its object goes (duck typing), so it cannot."""
    name, lang = fn.function_name, fn.language
    if lang == "go":
        return name[:1].islower()
    if lang == "java":
        return "private" in here
    return not fn.class_name or name.startswith(("_", "#"))


# a literal holding "{" is left in: it may be an f-string that calls something
_STRING = re.compile(r'"(?:\\.|[^"\\\n{])*"|\'(?:\\.|[^\'\\\n{])*\'')
# a leading dot marks an attribute (`x.name`); one character class first lets the engine skip ahead
_TOKEN = re.compile(r"[.A-Za-z_$][\w$]*")
_SELF_GETATTR = re.compile(r"""getattr\(\s*(?:self|cls)\s*,(?!\s*["']\w+["'])""")
# where a name can be spelled without being code: templates, config, docs
_TEXT_SUFFIXES = (
    ".cfg", ".htm", ".html", ".ini", ".j2", ".jinja", ".jinja2", ".json", ".mako", ".md", ".pyi",
    ".pyx", ".rst", ".sh", ".toml", ".txt", ".xml", ".yaml", ".yml",
)  # fmt: skip


def is_library(root: str | None) -> bool:
    """Whether outside code imports this project: it has packaging metadata and a package.

    Console scripts do not make it an application, as many libraries ship a command too.
    """
    if not root:
        return False
    base = Path(root)

    def says(name: str, *sections: str) -> bool:
        try:
            text = read_beneath(str(base), name, _MAX_FILE_BYTES).decode("utf-8", errors="replace")
        except OSError:
            return False
        return any(section in text for section in sections) if sections else True

    packaged = (
        says("pyproject.toml", "[project]", "[tool.poetry]")
        or says("setup.py")
        or says("setup.cfg", "[metadata]")
    )
    return packaged and any(
        next(base.glob(pattern), None) for pattern in ("*/__init__.py", "src/*/__init__.py")
    )


def _public_api(fn: ParsedFunction, rel: str, here: str) -> bool:
    """A public name in a public module: callers of a library that the project cannot show."""
    if fn.language != "python" or fn.function_name.startswith("_"):
        return False
    if (fn.class_name or "").startswith("_") or (not fn.class_name and here[:1].isspace()):
        return False  # a private class, or a nested function
    parts = rel.removesuffix(".py").split("/")
    return not any(p.startswith("_") and p != "__init__" for p in parts)


def _words(fn: ParsedFunction, code: str) -> set[str]:
    """Identifiers `code` uses, not counting comments, docstrings, strings and its own stubs."""
    code = _without_noise("\n" + code, fn.language == "python")
    if '"' in code or "'" in code:
        code = _STRING.sub(" ", code)
    return set(_TOKEN.findall(_DEF_NAME.sub(" ", code)))


class _Uses:
    """Which functions the names in a piece of code can mean.

    An untyped receiver, a value or a registry can hold any function of that name, so `x.name`
    means all of them and `name` the plain ones. Python code is read by its scoping rules.
    """

    def __init__(
        self,
        functions: list[ParsedFunction],
        files: _Files,
        family: Callable[[str], set[str] | None],
    ) -> None:
        self._files, self._family = files, family
        self._by_name: dict[str, list[ParsedFunction]] = defaultdict(list)
        for f in functions:
            self._by_name[f.function_name].append(f)
        self._imports: dict[str, dict[str, tuple[str, str]]] = {}
        # what an absolute import finds here: a name whose folder is not itself in a package, so
        # pkg/abc.py does not hide the standard abc
        self._ours: set[str] = set()
        for path in {f.file_path for f in functions if f.language == "python"}:
            folder, name = os.path.split(path.removesuffix(".py"))
            while name:
                if files.text(os.path.join(folder, "__init__.py")) is None:
                    self._ours.add(name)
                if files.rel(folder) in ("", "."):
                    break
                folder, name = os.path.split(folder)

    def of(self, fn: ParsedFunction, wanted: set[str]) -> list[ParsedFunction]:
        """The functions named in `wanted` that the code of `fn` may use."""
        source = fn.source_text or ""
        tokens = {t.lstrip(".") for t in _TOKEN.findall(source)}
        # parsing costs: only code that spells a name, or may build one, is worth it
        if wanted.isdisjoint(tokens - {fn.function_name}) and "attr(" not in source:
            return []
        names = names_of(fn.source_text) if fn.language == "python" else None
        if names is None:
            used = _words(fn, fn.source_text)
            return [
                f
                for name in wanted & tokens
                for f in self._by_name[name]
                if "." + name in used or (name in used and not f.class_name)
            ]
        return [f for name in wanted for f in self._by_name[name] if self._means(fn, names, f)]

    def _means(self, fn: ParsedFunction, names: Names, target: ParsedFunction) -> bool:
        name = target.function_name
        if name in names.own:
            family = self._family(fn.class_name) if fn.class_name else None
            if family is None or target.class_name in family:
                return True
        if any(name.startswith(p) for p in names.prefixes):
            return True
        if name in names.imported or (name in names.plain and target.file_path == fn.file_path):
            return True
        imports = self._imports_of(fn.file_path)
        if not target.class_name and any(
            there == name and here in names.plain for here, (_, there) in imports.items()
        ):
            return True
        if not target.class_name and name in names.plain and "*" in imports:
            return True
        return any(
            used == name and not self._external(imports.get(start)) for start, used in names.attrs
        )

    def base(self, fn: ParsedFunction, written: str) -> tuple[str | None, str]:
        """(module, name) of a base class; the module is None when the project defines it, ""
        when that cannot be told."""
        head, _, rest = written.partition(".")
        name = written.rsplit(".", 1)[-1]
        if fn.language != "python":
            return ("" if rest or name == fn.class_name else None), name
        imported = self._imports_of(fn.file_path).get(head)
        if imported is None:
            return ("" if rest or name == fn.class_name else None), name
        module, original = imported
        if not rest:
            name = original or name
        elif original:  # from package import module
            module = f"{module}.{original}"
        return (module if self._external(imported) else None), name

    def _external(self, imported: tuple[str, str] | None) -> bool:
        """Whether an import brings in something the project does not define."""
        if imported is None or imported[0].startswith("."):
            return False
        return imported[0].split(".")[0] not in self._ours

    def _imports_of(self, path: str) -> dict[str, tuple[str, str]]:
        if path not in self._imports:
            self._imports[path] = imports_of(self._files.text(path) or "")
        return self._imports[path]


def _live(
    roots: set[str],
    also: set[str],
    edges: dict[str, list[str]],
    functions: list[ParsedFunction],
    uses: _Uses,
) -> set[str]:
    """Everything `roots` may reach, by the graph's edges or by a name reached code uses.

    The code of `also` runs too, but that does not make `also` itself reached.
    """
    by_id = {f.id: f for f in functions}
    live, todo = set(roots), list(roots | also)
    reached: list[ParsedFunction] = []
    seen = 0
    while True:
        while todo:
            current = todo.pop()
            if fn := by_id.get(current):
                reached.append(fn)
            for nxt in edges.get(current, ()):
                if nxt not in live:
                    live.add(nxt)
                    todo.append(nxt)
        # names only matter for what no edge reached, so most code is never parsed
        wanted = {f.function_name for f in functions if f.id not in live}
        for fn in reached[seen:]:
            for used in uses.of(fn, wanted):
                if used.id not in live:
                    live.add(used.id)
                    todo.append(used.id)
        seen = len(reached)
        if not todo:
            return live


def _named_in_files(files: _Files, names: set[str]) -> set[str]:
    """Which of `names` a template or config of the project spells, or, unless private, a
    document: prose about a private function does not call it."""
    found: set[str] = set()
    if files.root is None or not names:
        return found
    for folder, dirs, entries in os.walk(files.root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _VENDORED]
        for entry in entries:
            if not entry.endswith(_TEXT_SUFFIXES):
                continue
            text = files.text(os.path.join(folder, entry)) or ""
            prose = entry.endswith((".md", ".rst", ".txt"))
            here = {n for n in names - found if n in text and not (prose and n.startswith("_"))}
            if here:
                found |= here & set(_WORD.findall(text))
    return found


def _quoted_names(
    texts: dict[str, str], names: set[str], by_file: dict[str, list[ParsedFunction]]
) -> set[str]:
    """Which of `names` a string of a Python file spells outside the function of that name."""
    found: set[str] = set()
    for path, text in texts.items():
        here = {n for n in names - found if n in text} if path.endswith((".py", ".pyi")) else None
        if not here:
            continue
        lines = strings_of(text, here)
        if lines is None:  # unreadable: any mention may be one
            found |= here & set(_WORD.findall(text))
            continue
        for name, at in lines.items():
            spans = [
                (f.start_line, f.end_line) for f in by_file.get(path, ()) if f.function_name == name
            ]
            if any(not any(a <= n <= b for a, b in spans) for n in at):
                found.add(name)
    return found


def dead_code(
    graph: IntentGraph,
    functions: list[ParsedFunction],
    *,
    root: str | None = None,
    store: FactStore | None = None,
    _files: _Files | None = None,
) -> list[dict[str, Any]]:
    """Functions nothing reachable from an entry root can mean, banded by evidence.

    Liveness over-approximates: calls, refs, and every name reached code uses. high: the name is
    spelled nowhere else (code, strings, templates, config); medium: only dead code spells it, or
    it is a public method or an override; low: something else spells it, or its class or a base
    may dispatch to it. No band is proven
    to 0.90 precision (eval/SUMMARY.md), so callers present all of them as candidates.
    """
    files = _files or _Files(root)
    # token corpus: every word in every file (or, if unreadable, the function texts)
    by_file: dict[str, list[ParsedFunction]] = defaultdict(list)
    for fn in functions:
        by_file[fn.file_path].append(fn)
    corpus: Counter[str] = Counter()
    prefixes: set[str] = set()  # "_get_current_%s" % x -> functions named _get_current_*
    texts = {
        path: files.text(path) or "\n".join(f.source_text or "" for f in fns)
        for path, fns in by_file.items()
    }
    texts |= files.bare_sources(set(by_file))  # e.g. Django urls.py: no functions
    for text in texts.values():
        corpus.update(_WORD.findall(text))
        prefixes.update(p for g in _DYN_PREFIX.findall(text) for p in g if len(p) >= 4)
    # class -> bases / methods, to detect overrides
    cls_bases: dict[str, set[str]] = defaultdict(set)
    cls_methods: dict[str, set[str]] = defaultdict(set)
    # (module, name) of bases defined elsewhere; the module is "" when it is not known
    outside: dict[str, set[tuple[str, str]]] = defaultdict(set)
    uses = _Uses(functions, files, lambda cls: family(cls))  # family() needs the classes first
    seen_bases: set[tuple[str, tuple[str, ...]]] = set()  # every method repeats its class's
    for fn in functions:
        if fn.class_name:
            cls_methods[fn.class_name].add(fn.function_name)
            if (key := (fn.class_name, tuple(fn.class_bases))) in seen_bases:
                continue
            seen_bases.add(key)
            for b in fn.class_bases:
                module, name = uses.base(fn, _base_head(b))
                if module is None or name != fn.class_name:
                    cls_bases[fn.class_name].add(name)
                if module is not None:
                    outside[fn.class_name].add((module, name))
    dynamic = {c for c, methods in cls_methods.items() if "__getattr__" in methods}
    dynamic.update(
        f.class_name
        for f in functions
        if f.class_name and _SELF_GETATTR.search(f.source_text or "")
    )
    subclasses: dict[str, set[str]] = defaultdict(set)
    for cls, bases in cls_bases.items():
        for b in bases:
            subclasses[b].add(cls)

    @functools.cache  # asked once per method; the sets are only read
    def ancestors(cls: str) -> tuple[set[str], set[tuple[str, str]]]:
        """(every base by name, those whose code we cannot see)"""
        seen: set[str] = set()
        unseen = set(outside[cls])
        todo = list(cls_bases.get(cls, ()))
        while todo:
            b = todo.pop()
            if b in seen or b == cls:
                continue
            seen.add(b)
            unseen |= outside.get(b, set())
            if b in cls_methods:
                todo.extend(cls_bases.get(b, ()))
            elif all(b != name for _, name in unseen):
                unseen.add(("builtins" if hasattr(builtins, b) else "", b))
        return seen, unseen

    @functools.cache
    def family(cls: str) -> set[str] | None:
        """Classes whose methods `self.x` in `cls` can mean: its own, its subclasses' and, since
        a mixin calls its siblings, all their bases. None: a metaclass, whose cls is any class."""
        below, todo = {cls}, [cls]
        while todo:
            for sub in subclasses.get(todo.pop(), set()) - below:
                below.add(sub)
                todo.append(sub)
        out = below.union(*(ancestors(c)[0] for c in below))
        return None if "type" in out or out & dynamic else out

    if store is None:
        from axiom.facts.build import build_store
        from axiom.facts.providers import ResolverProvider, ValueFlowProvider

        # Use.DEAD takes inferred edges: both providers
        store = build_store(functions, graph, (ResolverProvider(), ValueFlowProvider()))
    hidden = {
        f.id
        for f in functions
        if f.language == "python" and f.class_name and re.match(r"_(?!_.*__$)", f.function_name)
    }
    edges: dict[str, list[str]] = defaultdict(list)
    for kind in _LIVENESS:
        for fact in store.by_kind(kind):  # guessed ones too: dead means nothing may reach it
            # except a library handed the object: it calls no private name, and a call in the
            # project spells the name, which _live follows
            if fact.confidence not in ("may", "flow") or fact.object not in hidden:
                edges[fact.subject].append(fact.object)
    method_ids: dict[tuple[str, str], list[str]] = defaultdict(list)
    for fn in functions:
        if fn.class_name:
            method_ids[fn.class_name, fn.function_name].append(fn.id)
    unknown_base: set[str] = set()  # methods a class outside the project may call
    related: set[str] = set()  # overrides or is overridden: a contract someone may rely on
    for fn in functions:
        if not fn.class_name:
            continue
        anc, unseen = ancestors(fn.class_name)
        if any(
            fn.language != "python"
            or standard_base_calls(module, name, fn.function_name) is not False
            for module, name in unseen
        ):
            unknown_base.add(fn.id)
        for base in anc:  # an override lives with its base method, and the base with it
            for other in method_ids.get((base, fn.function_name), ()):
                related.update((fn.id, other))
                edges[other].append(fn.id)
                edges[fn.id].append(other)

    at_import = _module_roots(functions, texts, files)
    covered = _covered_lines(root)
    library = is_library(root)
    logger.info("dead code judges %s as %s", root, "a library" if library else "an application")
    roots: set[str] = set()
    private: set[str] = set()
    tests = {path for path in by_file if _is_test_file(files.rel(path))}
    for fn in functions:
        if fn.file_path in tests:
            roots.add(fn.id)
            continue
        lines = files.lines(fn.file_path)
        here = lines[fn.start_line - 1] if 0 < fn.start_line <= len(lines) else ""
        here = here or (fn.source_text or "").split("\n", 1)[0]
        decos = [m.group(1) for d in fn.decorators if (m := _DECO.match(d))]
        node = graph.nodes.get(fn.id)
        ran = covered.get(files.rel(fn.file_path), {})
        if _is_private(fn, here):
            private.add(fn.id)
        if (
            _is_entry(fn, here, decos)
            or at_import(fn)
            or (library and _public_api(fn, files.rel(fn.file_path), here))
            or (node and any(node.features.get(k) for k in _RUNTIME_COUNTS))
            or any(fn.start_line < n <= fn.end_line for n in ran)
        ):
            roots.add(fn.id)
    # an unknown base may call its methods, so what they use is live; the method is reported
    live = _live(roots, unknown_base, edges, functions, uses)

    cands = [f for f in functions if f.id not in live]
    need = {f.function_name for f in cands}
    own: Counter[str] = Counter()
    for f in functions:
        if (name := f.function_name) in need:
            source = f.source_text or ""
            # one substring hit cannot be two words: most bodies need no tokenising
            words = _WORD.findall(source).count(name) if source.count(name) > 1 else 1
            own[name] += f.stub_words + max(1, words)

    by_dead: Counter[str] = Counter()  # how often dead code spells another candidate's name
    for f in cands:
        by_dead.update(
            w for w in _WORD.findall(f.source_text or "") if w in need and w != f.function_name
        )
    # Python: reached code was read name by name, so only a string can still hide a caller
    in_dead = {u.id for f in cands for u in uses.of(f, need) if u.id != f.id}
    quoted = _quoted_names(texts, {n for n in need if corpus[n] > own[n]}, by_file)
    spelled = _named_in_files(files, need)

    # a live reader of what a function writes hints at a caller we cannot see
    readers = {f.object: f.subject for f in store.by_kind("consumes") if f.subject in live}
    feeds = {
        f.subject: (f.object, readers[f.object])
        for f in store.by_kind("produces")
        if f.object in readers
    }

    out_rows: list[dict[str, Any]] = []
    for fn in cands:
        name = fn.function_name
        others = corpus[name] - own[name]
        if fn.language == "python":
            in_string, only_dead = name in quoted, fn.id in in_dead
        else:
            in_string, only_dead = others > by_dead[name], others > 0
        if fn.id in unknown_base:
            conf, reason = "low", "a base class outside the project may call it"
        elif any(name.startswith(p) for p in prefixes):
            conf, reason = "low", "name matches a dynamically built prefix"
        elif fn.class_name in dynamic:
            # a looked-up name is in some string, or comes from outside: then it is not private
            conf = "medium" if fn.id in private and fn.class_name and not in_string else "low"
            reason = "its class looks members up by name (getattr)"
        elif in_string:
            conf, reason = "low", "nothing reached uses it, but a string or comment names it"
        elif only_dead:
            conf, reason = "medium", "only other dead code mentions it"
        elif name in spelled:
            conf, reason = "low", "a template, config or document names it"
        elif fn.id in related and not (fn.class_name and fn.id in private):
            conf, reason = "medium", "unreachable, but part of an override pair"
        elif fn.id in feeds:
            artifact, reader = feeds[fn.id]
            label = graph.nodes[reader].label if reader in graph.nodes else reader
            conf, reason = "medium", f"{artifact} is read by {label}; another writer may exist"
        elif fn.id not in private:
            conf, reason = "medium", "unmentioned, but a public method goes where its object goes"
        else:
            conf, reason = "high", "unreachable and mentioned nowhere else"
        out_rows.append(
            {
                "function_id": fn.id,
                "name": name,
                "qualified_name": fn.qualified_name or name,
                "file_path": files.rel(fn.file_path),
                "line": fn.start_line,
                "confidence": conf,
                "reason": reason,
            }
        )
    out_rows.sort(
        key=lambda d: (_CONF_ORDER[d["confidence"]], d["file_path"], d["line"], d["name"])
    )
    return out_rows


# ───────────────────────── unused imports ─────────────────────────
def unused_imports(code: str, language: str, file_path: str) -> list[dict[str, Any]]:
    """Python-only unused import detection; conservative around __all__, re-exports, strings."""
    if language != "python" or os.path.basename(file_path) == "__init__.py":
        return []
    if "import" not in code:
        return []
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return []
    used: set[str] = set()
    imports: list[ast.Import | ast.ImportFrom] = []
    tries: list[ast.Try] = []
    nodes: list[ast.AST] = [tree]
    for node in nodes:  # ast.walk order, without its per-node generators; grows as it goes
        for name in node._fields:
            value = getattr(node, name, None)
            if isinstance(value, list):
                nodes.extend(v for v in value if isinstance(v, ast.AST))
            elif isinstance(value, ast.AST) and not isinstance(value, ast.expr_context):
                nodes.append(value)
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, str) and len(node.value) < 300:
                # string annotations, __all__ entries, getattr/registry names
                used.update(_WORD.findall(node.value))
        elif isinstance(node, ast.Import | ast.ImportFrom):
            imports.append(node)
        elif isinstance(node, ast.Try):
            tries.append(node)
    lines = code.splitlines()
    in_try: set[int] | None = None
    out: list[dict[str, Any]] = []
    for node in imports:
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        if 0 < node.lineno <= len(lines) and "noqa" in lines[node.lineno - 1]:
            continue
        for a in node.names:
            if a.name == "*":
                continue
            bound = a.asname or a.name.split(".")[0]
            if bound in used:
                continue
            mod = (
                a.name
                if isinstance(node, ast.Import)
                else "." * node.level + (node.module or "") + "." + a.name
            )
            if in_try is None:
                in_try = {id(c) for t in tries for b in t.body for c in ast.walk(b)}
            out.append(
                {
                    "file_path": file_path,
                    "line": node.lineno,
                    "name": bound,
                    "module": mod,
                    "confidence": "medium" if id(node) in in_try else "high",
                }
            )
    out.sort(key=lambda d: (d["line"], d["name"]))
    return out


# ───────────────────────── dead files ─────────────────────────
_SEP = re.compile(r"[./\\]+")


def _mod_parts(path: str) -> list[str]:
    parts = [
        x
        for x in os.path.splitext(path.replace("\\", "/"))[0].split("/")
        if x not in ("", ".", "..")
    ]
    if parts and parts[-1] == "__init__":
        parts.pop()
    return parts


_PY_IMPORT = re.compile(
    r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]*\)|[^\n]*)|import[ \t]+([\w., \t]+))",
    re.M,
)


def _py_import_targets(text: str) -> set[str]:
    """Dotted import targets of a python source (for files with no parsed function)."""
    out: set[str] = set()
    for frm, names, plain in _PY_IMPORT.findall(text):
        if frm:
            frm = frm.lstrip(".")  # the relative level is not needed: targets match by suffix
            if frm:
                out.add(frm)
            out.update(
                f"{frm}.{n}" if frm else n for n in _WORD.findall(names.split("#")[0]) if n != "as"
            )
        else:
            out.update(x.strip() for x in plain.split(",") if x.strip())
    return out


def dead_files(
    graph: IntentGraph,
    functions: list[ParsedFunction],
    dead: list[dict[str, Any]],
    *,
    root: str | None = None,
) -> list[dict[str, Any]]:
    """Files whose functions are all dead (high/medium) and that no other file imports."""
    files = _Files(root)
    dead_ids = {d["function_id"] for d in dead if d.get("confidence") in ("high", "medium")}
    by_file: dict[str, list[ParsedFunction]] = defaultdict(list)
    for fn in functions:
        by_file[fn.file_path].append(fn)
    targets: dict[str, set[str]] = {}
    for path, fns in by_file.items():
        for fn in fns:
            for t in fn.imports.values():
                targets.setdefault(t, set()).add(path)
    for path, text in files.bare_sources(set(by_file)).items():
        for t in _py_import_targets(text):
            targets.setdefault(t, set()).add(path)
    candidates: dict[str, list[str]] = {}  # path -> the dotted segments an import would show
    for path, fns in sorted(by_file.items()):
        rel = files.rel(path)
        base = os.path.basename(path)
        if (
            not fns
            or any(f.id not in dead_ids for f in fns)
            or base in ("__init__.py", "__main__.py", "conftest.py", "setup.py", "main.py")
            or _is_test_file(rel)
        ):
            continue
        parts = _mod_parts(rel)
        candidates[path] = _SEP.split(".".join(parts[-2:]))
    needles = {tuple(n) for n in candidates.values()}
    sizes = {len(n) for n in needles}
    importers: dict[tuple[str, ...], set[str]] = defaultdict(set)
    for target, paths in targets.items() if needles else ():
        words = _SEP.sub(".", target).strip(".").split(".")
        for size in sizes:
            for k in range(len(words) - size + 1):
                if (window := tuple(words[k : k + size])) in needles:
                    importers[window] |= paths
    return [
        {
            "file_path": files.rel(path),
            "functions": len(by_file[path]),
            "reason": "every function is unused and no module imports this file",
        }
        for path, needle in candidates.items()
        if not importers.get(tuple(needle), set()) - {path}
    ]


# ───────────────────────── cycles ─────────────────────────
def _els_back_edges(m: int, edges: list[tuple[int, int, float]]) -> list[tuple[int, int, float]]:
    """Eades-Lin-Smyth ordering; returns edges pointing backwards in it (a feedback arc set)."""
    outs: list[list[tuple[int, float]]] = [[] for _ in range(m)]
    ins: list[list[tuple[int, float]]] = [[] for _ in range(m)]
    for u, v, w in edges:
        outs[u].append((v, w))
        ins[v].append((u, w))
    outc = [len(x) for x in outs]
    inc = [len(x) for x in ins]
    wout = [sum(w for _, w in x) for x in outs]
    win = [sum(w for _, w in x) for x in ins]
    alive = [True] * m
    heap = [(-(wout[v] - win[v]), v) for v in range(m)]
    heapq.heapify(heap)
    sinks: list[int] = [v for v in range(m) if outc[v] == 0]
    sources: list[int] = [v for v in range(m) if inc[v] == 0]
    s1: list[int] = []
    s2: list[int] = []

    def remove(v: int) -> None:
        alive[v] = False
        for u, w in ins[v]:
            if alive[u]:
                outc[u] -= 1
                wout[u] -= w
                if outc[u] == 0:
                    sinks.append(u)
                else:
                    heapq.heappush(heap, (-(wout[u] - win[u]), u))
        for x, w in outs[v]:
            if alive[x]:
                inc[x] -= 1
                win[x] -= w
                if inc[x] == 0:
                    sources.append(x)
                else:
                    heapq.heappush(heap, (-(wout[x] - win[x]), x))

    left = m
    while left:
        if sinks:
            v = sinks.pop()
            if alive[v]:
                s2.append(v)
                remove(v)
                left -= 1
        elif sources:
            v = sources.pop()
            if alive[v]:
                s1.append(v)
                remove(v)
                left -= 1
        else:
            while True:
                d, v = heapq.heappop(heap)
                if alive[v] and abs(-d - (wout[v] - win[v])) < 1e-9:
                    break
            s1.append(v)
            remove(v)
            left -= 1
    order = {v: i for i, v in enumerate(s1 + s2[::-1])}
    return [(u, v, w) for u, v, w in edges if order[u] >= order[v]]


# Edge visits the minimality pass may spend per component (about a second of work).
_PRUNE_BUDGET = 2_000_000


def _prune_fas(
    m: int, edges: list[tuple[int, int, float]], fas: list[tuple[int, int, float]]
) -> tuple[list[tuple[int, int, float]], bool]:
    """Put back every feedback edge that does not re-create a cycle (heaviest first).

    Keeps a topological order of the kept graph up to date (Pearce-Kelly), so each edge only
    searches the region of the order it disturbs. Exact minimisation is superlinear in the worst
    case, so it stops after `_PRUNE_BUDGET` edge visits. Returns (feedback edges, minimal);
    minimal is False when the budget ran out and the remaining edges were left unexamined.
    """
    drop = {(u, v) for u, v, _ in fas}
    succ: list[list[int]] = [[] for _ in range(m)]
    pred: list[list[int]] = [[] for _ in range(m)]
    for u, v, _ in edges:
        if (u, v) not in drop:
            succ[u].append(v)
            pred[v].append(u)
    order = [0] * m
    successors_first = list(TopologicalSorter(dict(enumerate(succ))).static_order())
    for i, x in enumerate(reversed(successors_first)):
        order[x] = i
    budget = _PRUNE_BUDGET

    def region(start: int, adj: list[list[int]], low: int, high: int) -> set[int]:
        nonlocal budget
        seen = {start}
        todo = [start]
        while todo and budget >= 0:
            for y in adj[todo.pop()]:
                budget -= 1
                if y not in seen and low <= order[y] <= high:
                    seen.add(y)
                    todo.append(y)
        return seen

    result: list[tuple[int, int, float]] = []
    queue = sorted(fas, key=lambda e: (-e[2], e[0], e[1]))
    for at, (u, v, w) in enumerate(queue):
        if order[u] >= order[v]:  # else the order already allows the edge
            after = region(v, succ, order[v], order[u])
            before = set() if u in after else region(u, pred, order[v], order[u])
            if budget < 0:
                return result + queue[at:], False
            if u in after:
                result.append((u, v, w))
                continue
            moved = sorted(before, key=order.__getitem__) + sorted(after, key=order.__getitem__)
            for x, slot in zip(moved, sorted(order[x] for x in moved), strict=True):
                order[x] = slot
        succ[u].append(v)
        pred[v].append(u)
    return result, True


def _shortest_cycle(start: int, comp: set[int], adj: dict[int, list[int]]) -> list[int]:
    prev = {start: -1}
    dq = deque([start])
    while dq:
        v = dq.popleft()
        for w in sorted(adj.get(v, ())):
            if w == start:
                path = [v]
                while prev[path[-1]] != -1:
                    path.append(prev[path[-1]])
                return path[::-1] + [start]
            if w in comp and w not in prev:
                prev[w] = v
                dq.append(w)
    return [start]


def cycles(
    graph: IntentGraph, *, level: str = "file", limit: int = 50, include_guessed: bool = False
) -> list[dict[str, Any]]:
    """SCCs (size > 1) with a shortest example cycle and weak-edge break suggestions."""
    ids, src, dst, w = _arrays(graph, include_guessed)
    nodes0 = graph.nodes
    if len(src):  # edges into test/nonprod files are not architecture
        try:
            base = os.path.commonpath(
                [os.path.dirname(n.file_path) or "." for n in nodes0.values()]
            )
        except ValueError:  # mixed absolute/relative paths
            base = ""
        keep = np.array(
            [not _is_test_file(nodes0[ids[d]].file_path[len(base) :]) for d in dst.tolist()]
        )
        src, dst, w = src[keep], dst[keep], w[keep]
    if not len(src):
        return []
    nodes = graph.nodes
    if level == "file":
        keys = sorted({nodes[i].file_path for i in ids})
        kid = {k: i for i, k in enumerate(keys)}
        owner = [kid[nodes[i].file_path] for i in ids]
    else:
        keys = ids
        owner = list(range(len(ids)))
    wedge: dict[tuple[int, int], float] = defaultdict(float)
    detail: dict[tuple[int, int], list[tuple[str, str]]] = defaultdict(list)
    for a, b, x in zip(src.tolist(), dst.tolist(), w.tolist(), strict=True):
        ka, kb = owner[a], owner[b]
        if ka != kb:
            wedge[(ka, kb)] += x
            detail[(ka, kb)].append((nodes[ids[a]].label, nodes[ids[b]].label))
    adj: list[list[int]] = [[] for _ in keys]
    for ka, kb in wedge:
        adj[ka].append(kb)
    comps = [sorted(c) for c in _tarjan(len(keys), adj) if len(c) > 1]
    comps.sort(key=lambda c: (-len(c), c[0]))

    def label(k: int) -> str:
        return keys[k] if level == "file" else nodes[keys[k]].label

    out: list[dict[str, Any]] = []
    for comp in comps[:limit]:
        cs = set(comp)
        loc = {g: i for i, g in enumerate(comp)}
        cedges = [(a, b, x) for (a, b), x in wedge.items() if a in cs and b in cs]
        local = [(loc[a], loc[b], x) for a, b, x in cedges]
        fas, minimal = _prune_fas(len(comp), local, _els_back_edges(len(comp), local))
        adj_c: dict[int, list[int]] = defaultdict(list)
        for a, b, _ in cedges:
            adj_c[a].append(b)
        path = _shortest_cycle(comp[0], cs, adj_c)
        on_path = set(zip(path, path[1:], strict=False))  # suggestions must cut the printed cycle
        cuts = sorted(  # cuts on the printed cycle first, then the rest of the minimum cut
            fas,
            key=lambda e: ((comp[e[0]], comp[e[1]]) not in on_path, e[2], comp[e[0]], comp[e[1]]),
        )
        sugg = []
        for u, v, x in cuts:
            a, b = comp[u], comp[v]
            pairs = detail[(a, b)]
            callees = sorted({c for _, c in pairs})[:5]
            callers = sorted({c for c, _ in pairs})[:5]
            hint = (
                f"Move {', '.join(callees)} out of {label(b)} (or invert via a callback/interface) "
                f"so {label(a)} no longer calls it; current callers: {', '.join(callers)}"
                if level == "file"
                else f"Break the call {label(a)} -> {label(b)}: inline {label(b)}, move it, "
                "or pass it in as a callback"
            )
            sugg.append({"source": keys[a], "target": keys[b], "weight": round(x, 4), "hint": hint})
        out.append(
            {
                "nodes": [keys[g] for g in comp],
                "size": len(comp),
                "edges": len(cedges),
                "example_path": [label(g) for g in path],
                "break_suggestions": sugg,
                **({} if minimal else {"minimal": False}),  # cut list could not be minimised
            }
        )
    return out


# ───────────────────────── hotspots ─────────────────────────
def _pagerank(n: int, src: np.ndarray, dst: np.ndarray, w: np.ndarray) -> np.ndarray:
    if n == 0:
        return np.zeros(0)
    r = np.full(n, 1.0 / n)
    outw = np.bincount(src, weights=w, minlength=n)
    dangling = outw == 0
    ratio = w / np.where(outw[src] > 0, outw[src], 1.0)
    for _ in range(100):
        new = np.bincount(dst, weights=r[src] * ratio, minlength=n)
        new = 0.85 * (new + r[dangling].sum() / n) + 0.15 / n
        done = np.abs(new - r).sum() < 1e-8
        r = new
        if done:
            break
    return r


def _betweenness(n: int, src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Brandes (level-synchronous, numpy). Exact when n <= 2000, else 256 seeded sources."""
    bc = np.zeros(n)
    if n == 0 or not len(src):
        return bc
    ptr, idx = _csr(n, src, dst)
    has_out = np.flatnonzero(ptr[1:] > ptr[:-1])
    if n <= 2000:
        sources = has_out
    else:
        sources = np.sort(np.random.default_rng(0).choice(has_out, min(256, len(has_out)), False))
    for s in sources.tolist():
        dist = np.full(n, -1, np.int32)
        sigma = np.zeros(n)
        dist[s], sigma[s] = 0, 1.0
        frontier = np.array([s])
        levels: list[tuple[np.ndarray, np.ndarray]] = []
        d = 0
        while frontier.size:
            st = ptr[frontier]
            cnt = ptr[frontier + 1] - st
            tot = int(cnt.sum())
            if tot == 0:
                break
            rs = np.repeat(frontier, cnt)
            tg = idx[np.arange(tot) + np.repeat(st - (np.cumsum(cnt) - cnt), cnt)]
            d += 1
            fresh = np.zeros(n, bool)
            fresh[tg[dist[tg] < 0]] = True
            nxt = np.flatnonzero(fresh)
            dist[nxt] = d
            ok = dist[tg] == d
            es, et = rs[ok], tg[ok]
            sigma += np.bincount(et, weights=sigma[es], minlength=n)
            levels.append((es, et))
            frontier = nxt
        delta = np.zeros(n)
        for es, et in reversed(levels):
            delta += np.bincount(es, weights=sigma[es] / sigma[et] * (1 + delta[et]), minlength=n)
        delta[s] = 0
        bc += delta
    if n > 2000 and len(sources):
        bc *= len(has_out) / len(sources)
    return bc


def _norm(a: np.ndarray) -> np.ndarray:
    m = float(a.max()) if len(a) else 0.0
    return a / m if m > 0 else np.zeros_like(a)


def hotspots(
    graph: IntentGraph, *, top: int = 20, include_guessed: bool = False
) -> list[dict[str, Any]]:
    """Top functions (fan_in >= 3) by centrality x (0.5 + risk)."""
    ids, src, dst, w = _arrays(graph, include_guessed)
    n = len(ids)
    if n == 0 or top <= 0:
        return []
    pr = _pagerank(n, src, dst, w)
    bt = _betweenness(n, src, dst)
    fin = np.bincount(dst, minlength=n)
    fout = np.bincount(src, minlength=n)
    risk = np.clip(np.array([graph.nodes[i].risk_score or 0.0 for i in ids]), 0.0, 1.0)
    parts = np.stack([0.4 * _norm(pr), 0.3 * _norm(bt), 0.3 * risk], axis=1)
    score = (parts[:, 0] + parts[:, 1]) / 0.7 * (0.5 + risk)
    pool = [i for i in range(n) if fin[i] >= 3]
    order = sorted(pool, key=lambda i: (-round(float(score[i]), 12), ids[i]))[:top]
    return [
        {
            "function_id": ids[i],
            "name": graph.nodes[ids[i]].label,
            "file_path": graph.nodes[ids[i]].file_path,
            "pagerank": float(pr[i]),
            "betweenness": float(bt[i]),
            "fan_in": int(fin[i]),
            "fan_out": int(fout[i]),
            "risk_score": float(risk[i]),
            "score": round(float(score[i]), 6),
            "parts": {
                "pagerank": round(float(parts[i, 0]), 6),
                "betweenness": round(float(parts[i, 1]), 6),
                "risk": round(float(parts[i, 2]), 6),
            },
        }
        for i in order
    ]


def articulation_points(
    graph: IntentGraph, *, top: int = 50, include_guessed: bool = False
) -> list[dict[str, Any]]:
    """Cut vertices of the undirected call graph, by components created when removed."""
    ids, src, dst, _ = _arrays(graph, include_guessed)
    n = len(ids)
    adj: list[set[int]] = [set() for _ in range(n)]
    for a, b in zip(src.tolist(), dst.tolist(), strict=True):
        adj[a].add(b)
        adj[b].add(a)
    nbrs = [sorted(x) for x in adj]
    disc = [-1] * n
    low = [0] * n
    sep = [0] * n  # DFS children c of v with low[c] >= disc[v]
    roots: set[int] = set()
    t = 0
    for root in range(n):
        if disc[root] != -1 or not nbrs[root]:
            continue
        roots.add(root)
        disc[root] = low[root] = t
        t += 1
        work = [(root, -1, 0)]
        while work:
            v, par, i = work.pop()
            if i < len(nbrs[v]):
                work.append((v, par, i + 1))
                w = nbrs[v][i]
                if disc[w] == -1:
                    disc[w] = low[w] = t
                    t += 1
                    work.append((w, v, 0))
                elif w != par:
                    low[v] = min(low[v], disc[w])
            elif par != -1:
                low[par] = min(low[par], low[v])
                if low[v] >= disc[par]:
                    sep[par] += 1
    out = []
    for v in range(n):
        c = sep[v] if v in roots else (sep[v] + 1 if sep[v] else 0)
        if c >= 2:
            out.append((c, v))
    out.sort(key=lambda x: (-x[0], ids[x[1]]))
    return [
        {
            "function_id": ids[v],
            "name": graph.nodes[ids[v]].label,
            "file_path": graph.nodes[ids[v]].file_path,
            "components_if_removed": c,
        }
        for c, v in out[:top]
    ]


# ───────────────────────── modules ─────────────────────────
def _rollup(
    members: dict[str, dict[str, Any]], pair_w: dict[tuple[str, str], float], key: str
) -> dict[str, Any]:
    ca: dict[str, set[str]] = defaultdict(set)
    ce: dict[str, set[str]] = defaultdict(set)
    fin: Counter[str] = Counter()
    fout: Counter[str] = Counter()
    for (a, b), x in pair_w.items():
        ce[a].add(b)
        ca[b].add(a)
        fout[a] += int(x)
        fin[b] += int(x)
    nodes = []
    for k in sorted(members):
        m = members[k]
        na, ne = len(ca[k]), len(ce[k])
        nodes.append(
            {
                key: k,
                "functions": m["functions"],
                "fan_in": fin[k],
                "fan_out": fout[k],
                "ca": na,
                "ce": ne,
                "instability": round(ne / (na + ne), 4) if na + ne else 0.0,
                "avg_risk": round(m["risk"] / m["functions"], 4) if m["functions"] else 0.0,
            }
        )
    edges = [
        {"source": a, "target": b, "weight": round(x, 4)} for (a, b), x in sorted(pair_w.items())
    ]
    return {"nodes": nodes, "edges": edges}


def _dir(p: str) -> str:
    return p.rpartition("/")[0] or "."


def _import_pairs(functions: list[ParsedFunction], files: _Files) -> set[tuple[str, str]]:
    """(importer, imported) project-file pairs from each function's resolved `imports`.

    A target resolves by its longest dotted prefix naming a project module, first relative to the
    importer's directory, then by unique path suffix (so `src/` layouts work). Ambiguous names stop.
    """
    rels = {f.file_path: files.rel(f.file_path) for f in functions}
    index: dict[str, str | None] = {}  # dotted module path suffix -> file, None when ambiguous
    for rel in set(rels.values()):
        parts = _mod_parts(rel)
        for k in range(len(parts)):
            key = ".".join(parts[k:])
            index[key] = rel if index.get(key, rel) == rel else None
    out: set[tuple[str, str]] = set()
    seen: set[tuple[str, str]] = set()
    for f in functions:
        a = rels[f.file_path]
        here = _mod_parts(a)[:-1]
        for t in f.imports.values():
            if (a, t) in seen:
                continue
            seen.add((a, t))
            tp = [x for x in _SEP.split(t) if x]
            hit: str | None = None
            for k in range(len(tp), 0, -1):
                keys = [".".join(here + tp[:k]), ".".join(tp[:k])]
                found = next((x for x in keys if x in index), None)
                if found is not None:
                    hit = index[found]
                    break
            if hit and hit != a:
                out.add((a, hit))
    return out


def modules(
    graph: IntentGraph,
    *,
    root: str | None = None,
    functions: list[ParsedFunction] | None = None,
) -> dict[str, Any]:
    """File- and directory-level dependency graph from call edges plus (given `functions`) imports.

    An import-only dependency weighs 1; a pair that also has calls keeps its call weight.
    """
    files = _Files(root)
    nodes = graph.nodes
    rel = {i: files.rel(n.file_path) for i, n in nodes.items()}
    fm: dict[str, dict[str, Any]] = defaultdict(lambda: {"functions": 0, "risk": 0.0})
    pm: dict[str, dict[str, Any]] = defaultdict(lambda: {"functions": 0, "risk": 0.0})
    for i, n in nodes.items():
        d = _dir(rel[i])
        for m, k in ((fm, rel[i]), (pm, d)):
            m[k]["functions"] += 1
            m[k]["risk"] += n.risk_score or 0.0
    fw: dict[tuple[str, str], float] = defaultdict(float)
    pw: dict[tuple[str, str], float] = defaultdict(float)
    for e in graph.call_edges(Use.METRICS, include_guessed=False, refs=False):
        if e.source in nodes and e.target in nodes:
            a, b = rel[e.source], rel[e.target]
            if a != b:
                fw[(a, b)] += float(e.weight or 1.0)
                da, db = _dir(a), _dir(b)
                if da != db:
                    pw[(da, db)] += float(e.weight or 1.0)
    for a, b in _import_pairs(functions or [], files):
        if a in fm and b in fm:
            fw.setdefault((a, b), 1.0)
            if _dir(a) != _dir(b):
                pw.setdefault((_dir(a), _dir(b)), 1.0)
    res = _rollup(fm, fw, "file")
    res["packages"] = _rollup(pm, pw, "file")
    return res


# ───────────────────────── clones ─────────────────────────
_KW = frozenset(
    "if else elif for while do return def class function fn func let var const import from as "  # noqa: SIM905
    "try except catch finally raise throw new in not and or is lambda with yield await async "
    "switch case break continue pass public private protected static void int string bool true "
    "false none null nil self this struct impl pub use match loop mut type interface enum "
    "extends implements package go defer chan range del global nonlocal assert".split()  # noqa: SIM905
)
_TOK = re.compile(  # groups: comment | string/number literal | identifier | other char
    r"""(#[^\n]*|//[^\n]*|/\*.*?\*/)|(\"\"\".*?\"\"\"|'''.*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
    r"""|`[^`]*`|\d[\w.]*)|([A-Za-z_$][\w$]*)|(\S)""",
    re.S,
)
_RNG = np.random.default_rng(12345)
# multiply-shift universal hashing on 32-bit shingle hashes (uint64 wraparound is intended)
_MH_A = _RNG.integers(1, 1 << 62, 64, dtype=np.uint64) * np.uint64(2) + np.uint64(1)
_MH_B = _RNG.integers(0, 1 << 62, 64, dtype=np.uint64)


def _tokens(src: str) -> list[str]:
    """Normalised token stream: identifiers->ID, literals->LIT, comments/whitespace dropped.

    shortcut: one regex tokenizer for every language (tokenize is ~10x slower); upgrade if a
    language needs real lexing (Rust lifetimes, Python f-string internals).
    """
    return [
        "LIT" if lit else (ident if ident in _KW else "ID") if ident else other
        for com, lit, ident, other in _TOK.findall(src)
        if not com
    ]


def _delegates(f: ParsedFunction) -> bool:
    """A Python function whose whole body is one call (`return await helper(...)`): its shared
    logic already lives in the helper, so repeated wrappers (e.g. one per route) aren't clones."""
    if f.language != "python":
        return False
    text = f.source_text.rstrip()
    # A function ending in a call ends in ")" (or ";"), unless a comment follows: skip the parse.
    if not text.endswith((")", ";")) and "#" not in text[text.rfind("\n") + 1 :]:
        return False
    try:
        tree = ast.parse(textwrap.dedent(f.source_text))
    except (SyntaxError, ValueError, RecursionError):
        return False
    fn = tree.body[0] if tree.body else None
    if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
    *setup, last = body or [ast.Pass()]
    if not isinstance(last, (ast.Return, ast.Expr)) or not all(  # `root = project.root_path`
        isinstance(st, ast.Assign) and isinstance(st.value, (ast.Name, ast.Attribute, ast.Constant))
        for st in setup
    ):
        return False
    v = last.value
    return isinstance(v.value if isinstance(v, ast.Await) else v, ast.Call)


def _without_containers(mem: list[ParsedFunction]) -> list[ParsedFunction]:
    """Drop members that contain another member of their file (`mem` sorted by file, line).

    A function is not a clone of the code nested inside it.
    """
    drop: set[int] = set()
    for _, in_file in groupby(mem, key=lambda f: f.file_path):
        inner_end = sys.maxsize  # smallest end among members starting further down
        for _, same_line in groupby(reversed(list(in_file)), key=lambda f: f.start_line):
            starts_here = list(same_line)
            ends = sorted(f.end_line for f in starts_here)
            for f in starts_here:
                if inner_end <= f.end_line or (len(ends) > 1 and ends[1] <= f.end_line):
                    drop.add(id(f))
            inner_end = min(inner_end, ends[0])
    return [f for f in mem if id(f) not in drop]


def clones(
    functions: list[ParsedFunction], *, min_tokens: int = 40, min_lines: int = 5
) -> list[dict[str, Any]]:
    """Type-1/2 clone groups (exact hash) and near clones (5-shingle MinHash + LSH).

    Every body of a near group has J >= 0.85 with the group leader; `similarity` is the lowest.
    """
    cand: list[tuple[ParsedFunction, list[str]]] = []
    for f in functions:
        if (f.end_line - f.start_line + 1) < min_lines or not f.source_text:
            continue
        tk = _tokens(f.source_text)
        if len(tk) >= min_tokens and not _delegates(f):
            cand.append((f, tk))
    # Representatives and leaders are chosen by position in this order, so sort: the result must
    # not depend on the order the files were walked or re-analysed in.
    cand.sort(key=lambda c: (c[0].file_path, c[0].start_line, c[0].function_name, c[0].id))
    exact: dict[str, list[int]] = defaultdict(list)
    for i, (_, tk) in enumerate(cand):
        exact[hashlib.sha1(" ".join(tk).encode(), usedforsecurity=False).hexdigest()].append(i)
    reps = [m[0] for m in exact.values()]  # one stream per distinct body
    sets: dict[int, np.ndarray] = {}
    sigs: list[np.ndarray] = []
    th: dict[str, int] = {}
    for r in reps:
        tk = cand[r][1]
        ids = np.array(
            [th[t] if t in th else th.setdefault(t, zlib.crc32(t.encode())) for t in tk], np.uint64
        )
        h = ids[:-4]
        for k in range(1, 5):  # polynomial 5-token shingle hash (uint64 wraparound is intended)
            h = h * np.uint64(1000003) + ids[k : len(ids) - 4 + k]
        sh = (h ^ (h >> np.uint64(32))) & np.uint64(0xFFFFFFFF)
        sets[r] = sh
        sigs.append(sh)
    sig = np.zeros((0, 64), np.uint32)  # minima are 32-bit: half the bytes to compare
    if sigs:  # one pass per hash function over all shingles, min per body via reduceat
        allsh = np.concatenate(sigs)
        starts = np.cumsum([0] + [len(x) for x in sigs[:-1]])
        sig = np.empty((len(sigs), 64), np.uint32)
        for k in range(64):
            hv = (_MH_A[k] * allsh + _MH_B[k]) >> np.uint64(32)
            sig[:, k] = np.minimum.reduceat(hv, starts)
    buckets: dict[tuple[int, tuple[int, ...]], list[int]] = defaultdict(list)
    for b in range(16):  # LSH: 16 bands x 4 rows
        for ri, row in enumerate(sig[:, 4 * b : 4 * b + 4].tolist()):
            buckets[(b, tuple(row))].append(ri)
    # distinct shingles of every body as dense ids, concatenated: body i is flat[ptr[i]:ptr[i + 1]]
    distinct = [np.unique(sets[r]) for r in reps]
    size = np.array([len(x) for x in distinct], np.int64)
    ptr = np.concatenate([[0], np.cumsum(size)])
    vocab, flat = np.unique(
        np.concatenate(distinct or [np.zeros(0, np.uint64)]), return_inverse=True
    )
    flat = flat.astype(np.int32)
    mark = np.zeros(len(vocab), np.uint8)

    def jaccard(i: int, others: np.ndarray) -> np.ndarray:
        """Exact shingle Jaccard of body i with each of `others`, in one vectorised pass."""
        mine = flat[ptr[i] : ptr[i + 1]]
        lens = size[others]
        starts = np.cumsum(lens) - lens
        at = np.arange(starts[-1] + lens[-1]) + np.repeat(ptr[others] - starts, lens)
        mark[mine] = 1
        inter = np.add.reduceat(mark.take(flat.take(at)), starts, dtype=np.int32)
        mark[mine] = 0
        return np.asarray(inter / (size[i] + lens - inter))

    # The most frequent shingles of each body as a bitset. Shared common shingles plus the smaller
    # count of other ones is an upper bound on an intersection, far cheaper than computing it.
    words = 32
    rank = np.empty(len(vocab), np.int64)
    rank[np.argsort(-np.bincount(flat, minlength=len(vocab)), kind="stable")] = np.arange(
        len(vocab)
    )
    ranked = rank[flat]
    common = ranked < 64 * words
    owner = np.repeat(np.arange(len(reps)), size)
    bits = np.zeros((len(reps), words), np.uint64)
    np.add.at(  # shingles of a body are distinct, so adding their bits is OR-ing them
        bits,
        (owner[common], ranked[common] >> 6),
        np.left_shift(np.uint64(1), (ranked[common] & 63).astype(np.uint64)),
    )
    rare = np.bincount(owner[~common], minlength=len(reps))

    def may_reach(i: int, others: np.ndarray) -> np.ndarray:
        """Those of `others` whose Jaccard with body i can be 0.85 or more."""
        inter = np.bitwise_count(bits.take(others, axis=0) & bits[i]).sum(axis=1, dtype=np.int64)
        inter += np.minimum(rare[others], rare[i])
        return np.asarray(others[inter >= 0.85 * (size[i] + size[others] - inter)])

    # Leader clustering: a body joins a group only if its Jaccard with that group's leader reaches
    # 0.85, so chains of small edits cannot connect unrelated code. Only leaders compare.
    shared: list[list[np.ndarray]] = [[] for _ in reps]
    for members in dict.fromkeys(tuple(m) for m in buckets.values() if len(m) > 1):  # bands repeat
        arr = np.array(members, np.int64)
        for i in members:
            shared[i].append(arr)
    free = np.ones(len(reps), bool)
    near: list[tuple[list[int], float]] = []  # (bodies, lowest Jaccard with the leader)
    # most bucket neighbours first: the centre of a family leads it, not one of its outliers
    for i in sorted(range(len(reps)), key=lambda i: (-sum(map(len, shared[i])), i)):
        if not free[i] or not shared[i]:
            continue
        free[i] = False
        others = np.concatenate([arr[free[arr]] for arr in shared[i]])
        # Jaccard cannot reach 0.85 when the set sizes differ by more than that
        others = others[(size[others] >= 0.85 * size[i]) & (0.85 * size[others] <= size[i])]
        others.sort()  # then drop repeats (np.unique hashes, which is far slower here)
        others = others[np.diff(others, prepend=-1) != 0]
        # J=0.85 gives ~54/64 matching minima; 51 is ~1 sigma lower, exact Jaccard decides
        others = others[np.count_nonzero(sig.take(others, axis=0) == sig[i], axis=1) >= 51]
        others = may_reach(i, others)
        if not len(others):
            continue
        j = jaccard(i, others)
        joined = others[j >= 0.85]
        if len(joined):
            free[joined] = False
            bodies = sorted([reps[i], *(reps[k] for k in joined.tolist())])
            near.append((bodies, float(j[j >= 0.85].min())))

    def group(kind: str, idxs: list[int], similarity: float) -> dict[str, Any]:
        mem = sorted(
            (cand[i][0] for i in idxs), key=lambda f: (f.file_path, f.start_line, f.function_name)
        )
        mem = _without_containers(mem)
        return {
            "kind": kind,
            "similarity": round(similarity, 4),
            "members": [
                {
                    "function_id": f.id,
                    "name": f.function_name,
                    "file_path": f.file_path,
                    "start_line": f.start_line,
                    "end_line": f.end_line,
                }
                for f in mem
            ],
            "tokens": len(cand[idxs[0]][1]),
        }

    res = [group("exact", m, 1.0) for m in exact.values() if len(m) > 1]
    res = [g for g in res if len(g["members"]) > 1]
    # near groups list one representative per distinct body (exact twins are in exact groups)
    res += [g for rs, low in near if len((g := group("near", rs, low))["members"]) > 1]
    res.sort(
        key=lambda g: (
            -g["tokens"] * len(g["members"]),
            g["members"][0]["file_path"],
            g["members"][0]["start_line"],
        )
    )
    for n, g in enumerate(res):
        g["group_id"] = f"c{n + 1}"
    return [{k: g[k] for k in ("group_id", "kind", "similarity", "members", "tokens")} for g in res]


# ───────────────────────── test impact ─────────────────────────
def is_test_fn(fn: ParsedFunction, is_test: Callable[[str], bool]) -> bool:
    """True if `fn` is itself a test."""
    if not is_test(fn.file_path):
        return False
    if fn.language in _JS or fn.language == "java":
        return True
    return fn.function_name.startswith(("test", "Test"))


# JS and Java test functions have no naming rule, so there the file name must say it is a test
_NAMED_TEST_FILE = re.compile(r"(\.(test|spec)\.[cm]?[jt]sx?|Tests?\.java)$")


def files_with_tests(
    functions: list[ParsedFunction], is_test: Callable[[str], bool]
) -> dict[str, list[ParsedFunction]]:
    """Test functions per file, for files that hold tests (not mere test-support files)."""
    out: dict[str, list[ParsedFunction]] = defaultdict(list)
    for f in functions:
        named = f.language != "java" and f.language not in _JS
        if (named or _NAMED_TEST_FILE.search(f.file_path)) and is_test_fn(f, is_test):
            out[f.file_path].append(f)
    return out


def _node_id(fn: ParsedFunction) -> str:
    if fn.language == "python":
        return "::".join(p for p in (fn.file_path, fn.class_name, fn.function_name) if p)
    if fn.language == "go":
        return f"{fn.file_path}:{fn.function_name}"
    if fn.language == "java":
        return f"{fn.class_name or PurePosixPath(fn.file_path).stem}#{fn.function_name}"
    return fn.file_path


def _test_entry(fid: str, f: ParsedFunction) -> dict[str, Any]:
    return {
        "function_id": fid,
        "name": f.function_name,
        "file_path": f.file_path,
        "node_id": _node_id(f),
    }


def direct_impact(
    graph: IntentGraph,
    functions: list[ParsedFunction],
    changed_ids: set[str],
    *,
    is_test: Callable[[str], bool],
) -> dict[str, Any]:
    """Only the tests that changed or call a changed function themselves. Not safe on its own:
    it is the static part of fast mode, which gets the rest from a coverage recording."""
    by_id = {f.id: f for f in functions}
    near = set(changed_ids)
    near.update(e.source for e in graph.call_edges(Use.TESTS) if e.target in changed_ids)
    tests = [_test_entry(i, by_id[i]) for i in near if i in by_id and is_test_fn(by_id[i], is_test)]
    tests.sort(key=lambda t: (t["node_id"], t["function_id"]))
    return {"tests": tests, "unmapped": [], "run_all": False, "reason": None}


def test_impact(
    graph: IntentGraph,
    functions: list[ParsedFunction],
    changed_ids: set[str],
    *,
    is_test: Callable[[str], bool],
    root: str | None = None,
    facts: Mapping[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Tests that could (transitively) run any changed function.

    Static guarantee (what `--fail-safe` rests on). A test is left out only if nothing it can run
    calls or names the changed function, its class (for implicitly called methods), or a
    module-level name bound to it. Module-level code reaches the tests that can import it; tests
    that reach a computed name (`getattr` with a composed string, `globals()[..]`, `eval`,
    `import_module`, a spawned Python) are always selected. `run_all` is set when no test reaches a
    changed function, or non-Python module code does. `--fail-safe` turns `run_all` into "ALL".

    Not covered: methods called only by code outside the project on a class with no external base;
    names that come from data files, the environment or input, or that reach `getattr` through a
    data structure filled elsewhere; reflection other than the above (`inspect`, `gc`); modules
    loaded by name from unscanned files (env vars, packaging metadata); non-test files collected
    by pytest itself (doctest-modules); source that is not scanned; state shared across tests
    (a registry or cache one test fills and another reads); classes built with `type()`. A helper
    or fixture in a file
    that has tests of its own selects those tests when nothing refers to it.
    """
    is_test = functools.cache(is_test)  # asked per unit, answered per path
    index = {f.id: i for i, f in enumerate(functions)}
    files = _Files(root)
    paths = {f.file_path for f in functions}
    scanned = facts or {}  # files the scan already covered need not be read again
    sources = {p: t for p in paths - set(scanned) if (t := files.text(p)) is not None}
    if not scanned:
        sources.update(files.bare_sources(paths))
    for name in ("pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml") if root else ():
        if (text := files.text(os.path.join(root or "", name))) is not None:
            sources[os.path.join(root or "", name)] = text
    reach = MayReach(
        functions,
        ((e.source, e.target) for e in graph.call_edges(Use.TESTS)),
        sources,
        is_test,
        scanned,
    )
    own_tests = files_with_tests(functions, is_test)
    tests_at = {index[f.id] for fns in own_tests.values() for f in fns}

    tests_in: dict[str, list[int]] = defaultdict(list)
    # (test unit) -> the other modules pytest collects it in again, because they import it
    again: dict[int, set[tuple[str, str]]] = {}
    for n in tests_at:
        f = functions[n]
        tests_in[f.file_path].append(n)
        if f.language == "python":
            prefix = "Test" if f.class_name else "test"
            found = reach.collected_as(f.file_path, f.class_name or f.function_name)
            again[n] = {(p, name) for p, name in found if name.startswith(prefix)}
            for path, _ in again[n]:  # what runs in that module runs this test there
                tests_in[path].append(n)

    @functools.cache
    def under(scope: str) -> tuple[int, ...]:
        if scope.endswith("/"):
            scope = "" if scope == "./" else scope
            return tuple({i for p, held in tests_in.items() if p.startswith(scope) for i in held})
        return tuple(tests_in.get(scope, ()) if scope else tests_at)

    @functools.cache
    def importing(mask: int) -> tuple[int, ...]:
        """Tests that run when one of the files of `mask` is imported."""
        found: set[int] = set()
        for p in reach.files_in(mask):
            found.update(under(reach.test_scope(p)))
        return tuple(found)

    @functools.cache
    def and_importers(scope: str, mask: int) -> tuple[int, ...]:
        return tuple({*under(scope), *importing(mask)})

    def runs_tests(i: int) -> Sequence[int] | None:
        """Tests unit `i` stands for; None when it stands for the whole suite."""
        if i in tests_at:
            return (i,)
        scope = reach.scope_of(i)
        if i < len(functions):
            if scope is None:
                return ()
            path = functions[i].file_path
            if reach.applies_on_import(i) and (mask := reach.visible(path)) != -1:
                return and_importers(scope, mask)
            return under(scope)
        path = reach.modules[i - len(functions)].path
        if (mask := reach.visible(path)) != -1:  # the tests that can import it
            return importing(mask)
        if scope is not None and (found := under(scope)):
            return found
        return () if is_test(path) else None

    hit: set[int] = set()
    unmapped: list[str] = []
    reason: str | None = None
    starts: list[int] = []
    own: set[int] = set()  # apart from `hit`: these say nothing about what the walks reach
    for cid in sorted(changed_ids):
        i = index.get(cid)
        if i is None:
            unmapped.append(cid)
            continue
        starts.append(i)
        seen = reach.walk([i], stop=lambda u: runs_tests(u) != ())
        if all(runs_tests(u) == () for u in seen):
            path = reach.path_of(i)
            if path in own_tests:
                own.update(index[f.id] for f in own_tests[path])
            else:
                unmapped.append(cid)
    if starts:
        added: dict[int, Sequence[int]] = {}  # many modules share one list; kept alive for id()
        # once every test is in, only non-Python module code could still say "run all"
        python = all(reach.language(i) == "python" for i in starts)
        everything = sum(functions[i].language == "python" for i in tests_at)

        def collect(u: int) -> bool:
            nonlocal reason
            found = runs_tests(u)
            if found is None:
                path = files.rel(reach.modules[u - len(functions)].path)
                reason = f"changed code runs when {path} is imported"
            elif id(found) not in added:
                added[id(found)] = found
                hit.update(found)
            return python and len(hit) >= everything

        # code computing names may run any change, so what reaches it does not depend on the
        # change: when that is already every test, the walk from the change cannot add one
        computed = reach.computed(starts)
        seen = reach.walk(computed, stop=collect) if computed else set()
        if python and everything and len(hit) >= everything:
            named = sorted(u for u in seen if u in reach.unbounded)[:3]
            where = ", ".join(
                f"{files.rel(functions[u].file_path)}:{functions[u].function_name} "
                f"(`{reach.unbounded[u]}`)"
                for u in named
            )
            reason = f"every test reaches code that computes names at run time: {where}"
        else:
            reach.walk(starts, stop=collect)
    hit |= own
    selected = {functions[i].id: functions[i] for i in hit}
    tests = [_test_entry(fid, f) for fid, f in selected.items()]
    for i in hit:  # imported tests also run in the importing module
        fid, f = functions[i].id, functions[i]
        for path, name in again.get(i, ()):
            node = "::".join((path, name, f.function_name) if f.class_name else (path, name))
            leaf = f.function_name if f.class_name else name
            tests.append({"function_id": fid, "name": leaf, "file_path": path, "node_id": node})
    for fid, f in selected.items():  # inherited tests also run under each subclass
        if f.language != "python" or not f.class_name:
            continue
        for path, cls in reach.subclass_tests(f.class_name):
            if is_test(path):
                node = f"{path}::{cls}::{f.function_name}"
                tests.append(
                    {
                        "function_id": fid,
                        "name": f.function_name,
                        "file_path": path,
                        "node_id": node,
                    }
                )
    tests.sort(key=lambda t: (t["node_id"], t["function_id"]))
    if changed_ids and (built := reach.dynamic_tests()) is not None:
        reason = f"{files.rel(built)} makes names at run time: its tests are not all known"
    return {
        "tests": tests,
        "unmapped": unmapped,
        "run_all": bool(unmapped or reason),
        "reason": reason,
    }


# ───────────────────────── summary ─────────────────────────
def summary(
    graph: IntentGraph,
    functions: list[ParsedFunction],
    *,
    root: str | None = None,
    include_guessed: bool = False,
) -> dict[str, Any]:
    """Headline counts of every analysis."""
    files = _Files(root)
    dead = dead_code(graph, functions, root=root, _files=files)
    n_unused = 0
    for path in sorted({f.file_path for f in functions if f.language == "python"})[
        :MAX_IMPORT_FILES
    ]:
        text = files.text(path)
        if text:
            n_unused += len(unused_imports(text, "python", path))
    hs = hotspots(graph, top=1, include_guessed=include_guessed)
    return summary_of(
        dead,
        unused=n_unused,
        dead_files=len(dead_files(graph, functions, dead, root=root)),
        cycles=cycles(graph, level="file", include_guessed=include_guessed),
        clones=clones(functions),
        top_hotspot={**hs[0], "file_path": files.rel(hs[0]["file_path"])} if hs else None,
        modules=modules(graph, root=root, functions=functions),
    )


def summary_of(
    dead: list[dict[str, Any]],
    *,
    unused: int,
    dead_files: int,
    cycles: list[dict[str, Any]],
    clones: list[dict[str, Any]],
    top_hotspot: dict[str, Any] | None,
    modules: dict[str, Any],
) -> dict[str, Any]:
    """`summary` from results already computed (`top_hotspot` with a root-relative path)."""
    live = [m for m in modules["nodes"] if m["ca"] > 0]
    unstable = max(live, key=lambda m: (m["instability"], m["ce"], m["file"]), default=None)
    return {
        "dead": {
            "high": sum(d["confidence"] == "high" for d in dead),
            "medium": sum(d["confidence"] == "medium" for d in dead),
            "low": sum(d["confidence"] == "low" for d in dead),
            "total": len(dead),
        },
        "unused_imports": unused,
        "dead_files": dead_files,
        "cycles": len(cycles),
        "largest_cycle": max((c["size"] for c in cycles), default=0),
        "clones": {
            "groups": len(clones),
            "duplicated_lines": sum(
                m["end_line"] - m["start_line"] + 1 for g in clones for m in g["members"][1:]
            ),
        },
        "top_hotspot": top_hotspot,
        "modules": {
            "count": len(modules["nodes"]),
            "most_unstable": (
                {"file": unstable["file"], "instability": unstable["instability"]}
                if unstable
                else None
            ),
        },
    }
