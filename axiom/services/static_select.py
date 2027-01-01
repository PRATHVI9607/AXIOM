"""May-reach relation for static test selection: over-approximates every way code can be run."""

# The resolved call graph is precise and therefore incomplete. A test may only be dropped when
# nothing it runs could reach the change, so here a unit "may reach" a function when it merely
# names it (call, value, string, fixture parameter), names its class (implicit methods), or
# names something bound to it at module level. Code that computes names at run time reaches all.

from __future__ import annotations

import ast
import builtins
import functools
import re
import sys
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from axiom.services.ast_service import EXT_TO_LANG, ParsedFunction
from axiom.services.module_paths import ModuleIndex

_LEX = re.compile(
    r"""(?P<comment>\#[^\n]*|//[^\n]*|/\*.*?\*/)"""
    r"""|(?P<prefix>\b[rRbBuUfF]{1,2})?(?P<str>\"\"\".*?\"\"\"|'''.*?'''"""
    r"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)"""
    r"""|(?P<dot>\.\s*)?(?P<chain>[^\W\d]\w*(?:\s*\??\.\s*[^\W\d]\w*)*)""",
    re.S,
)
_PY_LEX = re.compile(_LEX.pattern.replace(r"|//[^\n]*|/\*.*?\*/", ""), re.S)  # `//` divides
_DOTTED_STRING = re.compile(r"""["'](\w+(?:\.\w+)*)["']""")
_DOTTED = re.compile(r"\b[A-Za-z_]\w*(?:\.\w+)+")
_CONFIG = (".ini", ".toml", ".cfg")  # they can name modules pytest loads for every test
_NAMELIKE = re.compile(r"[\w.:]+")
_WORD = re.compile(r"[^\W\d]\w*")
_SUPER = re.compile(r"\bsuper(?:\s*\([^()]*\))?\s*\??\.")
_ASSIGNED = re.compile(r"[ \t]*=(?![=>])")
_HEADER = re.compile(r"\b(?:def|class|function|func|fn)\s+\w+")
# `getattr(obj, name)` is bounded when `name` is a literal, has a literal prefix, or is a local
# holding a whole name (whoever wrote that string already counts as mentioning it). A parameter may
# be composed by any caller, except in attribute forwarding.
_ARG = r"(?:[^(),]|\((?:[^()]|\([^()]*\))*\))+"
_GETATTR = re.compile(rf"""\bgetattr\s*\({_ARG},\s*(?P<name>{_ARG})""")
_PREFIX = re.compile(r"""^(?:f["']([A-Za-z_]\w*)\{|["']([A-Za-z_]\w*)(?:%[sd]["']$|["']\s*\+))""")
_WHOLE = re.compile(r"""^(?:["']\w+["']|[^\W\d]\w*)$""")
# names computed at run time: could run anything
_UNBOUNDED = re.compile(
    r"(?:\b(?:globals|locals)\(\)|\bvars\([^()]*\)|__dict__)\s*(?:\[|\.(?:get|values|items)\b)"
    r"|(?<![\w.])(?:eval|exec)\s*\(|\b(?:import_module|__import__|attrgetter|methodcaller)\b"
    r"|\brunpy\.|\.(?:getMethod|getDeclaredMethod|MethodByName|forName)\s*\("
)
# another process runs project code only if it is a Python one; a test may run anything
_SPAWNS = re.compile(r"\bsubprocess\.|\bos\.(?:system|popen|exec\w*|spawn\w*)\b")
_RUNS_PYTHON = re.compile(r"""sys\.executable|\bpython|\.py\b|["']-m["']""")
_JS_UNBOUNDED = re.compile(r"""[\w$\])]\s*\[\s*[^\]\d"'\s][^\]]*\]\s*\(""")
_JS = {"javascript", "typescript", "tsx", "jsx"}
_IMPLICIT_THIS = {"java", "cpp", "rust"}
_ALL = -1  # file mask: visible everywhere
_FORWARDERS = {"__getattr__", "__getattribute__", "__setattr__", "__delattr__"}
_SELF = {"self", "cls", "this", "__super__"}
_TRANSPARENT_BASES = {"object", "ABC", "Generic", "Protocol"}
_INIT = {"__init__", "__new__", "__post_init__", "__init_subclass__", "__set_name__"}
_SETUP = re.compile(r"(?i)^(?:async)?(?:setup|teardown)(?:_?(?:method|class|module|function))?$")


def _composed(name: str, code: str) -> bool:
    """`name` is assigned from an expression that builds a new string."""
    if name[:1] in "\"'":
        return False
    return bool(re.search(rf"""(?<![\w.]){name}\s*(?:\+=|=(?!=)[^\n]*(?:[+%(]|\bf["']))""", code))


def _link_lang(language: str) -> str:
    return "javascript" if language in _JS else "cpp" if language == "c" else language


def tarjan(n: int, adj: list[list[int]]) -> list[list[int]]:
    """Iterative Tarjan SCC; every component (singletons too), successors before predecessors."""
    index = [-1] * n
    low = [0] * n
    on = [False] * n
    stack: list[int] = []
    out: list[list[int]] = []
    counter = 0
    for root in range(n):
        if index[root] != -1:
            continue
        work = [(root, 0)]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on[root] = True
        while work:
            v, i = work.pop()
            if i < len(adj[v]):
                work.append((v, i + 1))
                w = adj[v][i]
                if index[w] == -1:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on[w] = True
                    work.append((w, 0))
                elif on[w]:
                    low[v] = min(low[v], index[w])
            else:
                if work:
                    p = work[-1][0]
                    low[p] = min(low[p], low[v])
                if low[v] == index[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        on[w] = False
                        comp.append(w)
                        if w == v:
                            break
                    out.append(comp)
    return out


@dataclass
class _Module:
    """Module- and class-level code of one file: it runs on import."""

    path: str
    language: str


def _base(name: str) -> str:
    return re.split(r"[\[<(]", name)[0].split(".")[-1].strip()


Mention = tuple[str, str, str]


def file_facts(path: str, text: str, functions: list[ParsedFunction]) -> dict[str, Any]:
    """Everything `path` contributes to the may-reach relation (JSON-safe, path-local)."""
    return _FileScan(path, text, functions).facts()


def _scan(
    functions: list[ParsedFunction],
    sources: dict[str, str],
    scanned: Mapping[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Facts of every file: the ones the scan already made, else made here from `sources`."""
    by_file: dict[str, list[ParsedFunction]] = {p: [] for p in (*sources, *scanned)}
    for f in functions:
        by_file.setdefault(f.file_path, []).append(f)
    out: dict[str, dict[str, Any]] = {}
    for path, fns in by_file.items():
        facts = scanned.get(path)
        if facts is None or len(facts["units"]) != len(fns):
            facts = file_facts(path, sources.get(path, ""), fns)
        out[path] = facts
    return out


class _FileScan:
    """Everything one file contributes, computed from its text and functions alone."""

    def __init__(self, path: str, text: str, functions: list[ParsedFunction]) -> None:
        self.path = path
        self.text = text
        self.functions = functions
        self.imports = functions[0].imports if functions else {}
        self.scopes: dict[int, tuple[set[str], set[str]]] = {}  # line of `def` -> bound names

    def _external(self, head: str) -> str | None:
        """None if `head` is stdlib; else the top package that must be in the project for names
        on it to mean project code ("" when there is nothing to check)."""
        target = self.imports.get(head, "")
        root = target.split(".")[0]
        if root in sys.stdlib_module_names:
            return None
        return root if target and not target.startswith(".") else ""

    def _plain_decorator(self, head: ast.expr) -> bool:
        """A builtin, stdlib or pytest decorator: it keeps no registry this module has to model
        (pytest's fixtures and marks are modelled on their own)."""
        root = head
        while isinstance(root, ast.Attribute):
            root = root.value
        if not isinstance(root, ast.Name):
            return False
        target = self.imports.get(root.id, "")
        if not target:
            return isinstance(head, ast.Name) and hasattr(builtins, head.id)
        top = target.split(".")[0]
        return top in sys.stdlib_module_names or top == "pytest"

    def mentions(self, code: str, language: str) -> Iterator[Mention]:
        """(receiver, name, external root) of every name in `code`; receiver "" bare, "." unknown,
        or self/cls/this. The root says which import must be a project module for it to count."""
        lex = _PY_LEX if language == "python" else _LEX
        for m in lex.finditer(code):
            if (text := m["str"]) is not None:
                if "f" in (m["prefix"] or "").lower() or text.startswith("`"):
                    for inner in re.findall(r"\{([^{}]*)\}", text):
                        yield from self.mentions(inner, language)
                body = text.strip("\"'`")
                if _NAMELIKE.fullmatch(body):  # getattr / registry / dotted-path strings
                    for word in _WORD.findall(body):
                        yield ".", word, ""
                        yield "", word, ""
            elif m["chain"]:
                parts = [p.strip(" \t\n?") for p in m["chain"].split(".")]
                if not m["dot"] and len(parts) == 1 and _ASSIGNED.match(code, m.end()):
                    continue  # `name = ..` / `f(name=..)` writes a name, it does not use one
                ext = ""
                if not m["dot"]:
                    if language == "python" and len(parts) > 1:
                        outside = self._external(parts[0])
                        if outside is None:
                            continue
                        ext = outside
                    yield "", parts[0], ext
                    if target := self.imports.get(parts[0]):
                        yield "", re.split(r"[./:]", target)[-1], ext  # `import x as y`
                for k, name in enumerate(parts[0 if m["dot"] else 1 :]):
                    own = not m["dot"] and k == 0 and parts[0] in _SELF
                    yield parts[0] if own else ".", name, ext

    def unit(self, f: ParsedFunction) -> list[Any]:
        """[mentions, getattr prefixes, computes names, spawns, fixture aliases] of a function."""
        code = "\n".join([*f.decorators, f.source_text or ""])
        # `super().name` dispatches inside the hierarchy, or to a base outside the project
        text = _SUPER.sub("__super__.", _HEADER.sub(" ", code))
        # a parameter is a local, except where the framework injects it by name (fixtures)
        fixture = any("fixture" in d for d in f.decorators)
        injected = fixture or f.function_name.startswith("test")
        params, bound = self.scopes.get(f.start_line, (set(), set()))
        local = bound if injected else params | bound
        found = {
            mention
            for mention in self.mentions(text, f.language)
            if mention[1] != "__super__" and (mention[0] or mention[1] not in local)
        }
        computed = ""  # the construct that builds names at run time
        prefixes: list[str] = []
        if "getattr" in code:
            for match in _GETATTR.finditer(code):
                name = match["name"].strip()
                if hit := _PREFIX.match(name):
                    prefixes.append(hit[1] or hit[2])
                elif (
                    not _WHOLE.match(name)
                    or (name in params and f.function_name not in _FORWARDERS)
                    or _composed(name, self.text or code)
                ):
                    computed = "getattr"
        spawns = 0
        if _SPAWNS.search(code):  # 2: runs Python whoever calls it, 1: only matters in a test
            spawns = 2 if _RUNS_PYTHON.search(code) else 1
        if not computed and (found_name := _UNBOUNDED.search(code)):
            computed = found_name[0].strip(" ([.")
        if not computed and _link_lang(f.language) == "javascript" and _JS_UNBOUNDED.search(code):
            computed = "obj[name]()"
        aliases = [
            named[1]
            for line in f.decorators
            if "fixture" in line and (named := re.search(r"""\bname\s*=\s*["'](\w+)""", line))
        ]
        return [list(found), prefixes, computed, spawns, aliases]

    def python_module(self, tree: ast.Module) -> tuple[list[Mention], list[list[str]]]:
        """(names used while importing, [source, bound as, external root]) of module code."""
        called: set[Mention] = set()
        binds: set[tuple[str, str, str]] = set()
        by_name = {f.function_name: f for f in self.functions}

        def names(node: ast.AST) -> Iterator[Mention]:
            return self.mentions(ast.unparse(node), "python")

        def bind(source: str, target: str, ext: str = "") -> None:
            if source != target:
                binds.add((source, target, ext))

        def register(decorator: ast.expr, bound: str) -> None:
            """A decorator may keep `bound` somewhere: on its object, in a global it uses or in a
            registry of its own module. So importing this module counts as handing `bound` over,
            like `register(bound)` does, unless the decorator is a builtin or stdlib one."""
            head = decorator.func if isinstance(decorator, ast.Call) else decorator
            if not self._plain_decorator(head):
                called.update((("", bound, ""), (".", bound, "")))
            if isinstance(head, ast.Attribute):
                owner = ast.unparse(head.value).split(".")[0]
                ext = self._external(owner)
                if ext is None:
                    return  # `@t.overload`: nothing of ours keeps it
                imported = self.imports.get(owner)
                if owner in module_names or (imported and imported.rsplit(".", 1)[-1] == owner):
                    if owner in module_names:
                        bind(bound, owner)
                    return
                bind(bound, owner, ext)
            elif isinstance(head, ast.Name) and (f := by_name.get(head.id)):
                for used in _WORD.findall(f.source_text):
                    if used in module_names:
                        bind(bound, used)

        def run(node: ast.AST) -> None:
            """Calls made while importing."""
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    called.update(names(sub))

        def visit(body: list[ast.stmt]) -> None:
            for node in body:
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    for d in node.decorator_list:
                        if isinstance(d, ast.Call):
                            run(d)
                        else:
                            called.update(names(d))
                        register(d, node.name)
                    run(node.args)
                elif isinstance(node, ast.ClassDef):
                    for d in node.decorator_list:
                        called.update(names(d))
                        register(d, node.name)
                    for kw in node.keywords:
                        called.update(names(kw.value))
                    visit(node.body)
                elif isinstance(node, ast.If) and "__name__" in ast.unparse(node.test):
                    continue
                elif isinstance(node, ast.If | ast.Try | ast.With | ast.For | ast.While):
                    for field, value in ast.iter_fields(node):
                        if field in ("body", "orelse", "finalbody"):
                            visit(value)
                        elif field == "handlers":
                            for handler in value:
                                visit(handler.body)
                        elif isinstance(value, ast.expr):
                            run(value)
                        elif field == "items":
                            for item in value:
                                run(item)
                elif isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
                    run(node)
                    if node.value is None:
                        continue
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    bound = {w for t in targets for w in _WORD.findall(ast.unparse(t))}
                    for _, source, _ext in names(node.value):
                        for target in bound:
                            bind(source, target)
                elif not isinstance(node, ast.Import | ast.ImportFrom):
                    run(node)
                    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                        call = node.value
                        owners = [w for w in _WORD.findall(ast.unparse(call.func))[:1]]
                        for arg in (*call.args, *(k.value for k in call.keywords)):
                            for _, source, _ext in names(arg):
                                for owner in owners:
                                    if owner in module_names:
                                        bind(source, owner)

        module_names = {
            n.id
            for stmt in tree.body
            if isinstance(stmt, ast.Assign | ast.AnnAssign)
            for n in ast.walk(stmt)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        }
        visit(tree.body)
        return list(called), [list(b) for b in binds]

    def other_module(self, language: str) -> list[Mention]:
        """Names used by the code of a non-Python file that is outside every function."""
        inside = [(f.start_line, f.end_line) for f in self.functions]
        rest = "\n".join(
            line
            for n, line in enumerate(self.text.splitlines(), 1)
            if not any(a <= n <= b for a, b in inside)
        )
        rest = re.sub(r"(?m)^\s*(?:import|export\s+\{|package|using|#include)\b.*$", "", rest)
        return list(self.mentions(rest, language))

    def facts(self) -> dict[str, Any]:
        """JSON-safe facts of the file."""
        out: dict[str, Any] = {"classes": [], "imports": [], "strings": [], "binds": []}
        out["froms"] = []  # [module, name or "*", bound as] of every `from .. import`
        called: list[Mention] | None = None
        if self.path.endswith((".py", ".pyi")):
            tree = _parse(self.text)
            written: set[str] = set()
            for node in _statements(tree):
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    self.scopes[node.lineno] = _bound(node)
                elif isinstance(node, ast.ClassDef):
                    out["classes"].append([node.name, [_base(ast.unparse(b)) for b in node.bases]])
                elif isinstance(node, ast.Import):
                    written.update(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    base = "." * node.level + (node.module or "")
                    written.add(base)
                    out["froms"] += [[base, a.name, a.asname or a.name] for a in node.names]
                    glue = "" if base.endswith(".") else "."
                    written.update(f"{base}{glue}{a.name}" for a in node.names if a.name != "*")
            out["mutates"] = _mutates_namespace(tree)
            out["imports"] = sorted(written)
            out["strings"] = sorted(set(_DOTTED_STRING.findall(self.text)))
            called, out["binds"] = self.python_module(tree)
        elif self.path.endswith(_CONFIG):
            out["strings"] = sorted(set(_DOTTED.findall(self.text)))
        elif language := EXT_TO_LANG.get(PurePosixPath(self.path).suffix.lower()):
            called = self.other_module(language)
            out["language"] = language
        out["module"] = called
        out["units"] = [self.unit(f) for f in self.functions]
        return out


def _mutates_namespace(tree: ast.Module) -> bool:
    """True if the module may add names to itself that no `def` or assignment shows: a
    `globals()` (`vars()`, module-level `locals()`, `sys.modules[__name__]`) that is not merely
    read, or an `exec` run while importing."""
    at_import: set[ast.AST] = set()
    todo: list[ast.AST] = [tree]
    while todo:
        node = todo.pop()
        at_import.add(node)
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            todo.extend(ast.iter_child_nodes(node))
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.args:
            if node.func.id not in ("globals", "vars", "locals"):
                continue
            if node.func.id == "locals" and node not in at_import:
                continue
        elif isinstance(node, ast.Subscript) and ast.unparse(node) == "sys.modules[__name__]":
            pass
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "exec" and node in at_import:
                return True
            continue
        else:
            continue
        use = parents[node]
        if isinstance(use, ast.Attribute) and isinstance(use.ctx, ast.Load):
            if isinstance(node, ast.Subscript) or use.attr in ("get", "keys", "values", "items"):
                continue
        elif isinstance(use, ast.Subscript) and use.value is node and isinstance(use.ctx, ast.Load):
            continue
        return True
    return False


class MayReach:
    """Who may run whom. `referrers(i)` are the units that could run function `i`."""

    def __init__(
        self,
        functions: list[ParsedFunction],
        edges: Iterable[tuple[str, str]],
        sources: dict[str, str],
        is_test: Callable[[str], bool],
        scanned: Mapping[str, dict[str, Any]] | None = None,
    ) -> None:
        self.is_test = is_test
        self.functions = functions
        self.modules: list[_Module] = []
        ids = {f.id: i for i, f in enumerate(functions)}
        self.callers: dict[int, list[int]] = defaultdict(list)
        for source, target in edges:
            if source in ids and target in ids:
                self.callers[ids[target]].append(ids[source])
        # indexes: (language, name) -> units mentioning it
        self.bare: dict[tuple[str, str], set[int]] = defaultdict(set)
        self.attr: dict[tuple[str, str], set[int]] = defaultdict(set)
        self.self_attr: dict[tuple[str, str, str], set[int]] = defaultdict(set)
        self.prefixes: dict[tuple[str, str], set[int]] = defaultdict(set)
        # name -> (what it is bound as, in which file; "" = visible everywhere)
        self.alias: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
        self.unbounded: dict[int, str] = {}  # unit -> what makes it compute names
        self.test_classes: dict[str, set[tuple[str, str]]] = defaultdict(set)  # base -> (file, cls)
        facts = _scan(functions, sources, scanned or {})
        self._parts = {
            part
            for path in facts
            for part in (*PurePosixPath(path).parts, PurePosixPath(path).stem)
        }
        self._declared: dict[str, set[str]] = defaultdict(set)  # class -> files
        self._subclass_tests: dict[str, list[tuple[str, str]]] = {}
        self._hierarchy(facts)
        order: dict[str, int] = defaultdict(int)
        for i, f in enumerate(functions):
            self._unit(i, f, facts[f.file_path]["units"][order[f.file_path]])
            order[f.file_path] += 1
        self.importers = self._import_graph(facts)
        self._facts, self._index = facts, ModuleIndex(facts)
        self._visibility(sorted(facts))
        self.enclosing = _enclosing(functions)
        for path in facts:
            self._module(path, facts[path])
        self._units_of: dict[str, list[int]] = defaultdict(list)  # file -> its units
        for u in range(len(functions) + len(self.modules)):
            self._units_of[self.path_of(u)].append(u)
        self._in_files: dict[int, set[int]] = {}  # file mask -> units of those files

    # ── imports ─────────────────────────────────────────
    def _import_graph(self, facts: dict[str, dict[str, Any]]) -> dict[str, set[str]]:
        """Python file -> files whose import (or dotted-path string) runs it."""
        index = ModuleIndex(facts)
        out: dict[str, set[str]] = defaultdict(set)
        inits = {
            str(PurePosixPath(p).parent): p for p in facts if PurePosixPath(p).name == "__init__.py"
        }
        packages: dict[str, set[str]] = defaultdict(set)  # package name -> every file below it
        for path in (p for p in facts if p.endswith((".py", ".pyi"))):
            for folder in PurePosixPath(path).parents:
                if init := inits.get(str(folder)):
                    packages[folder.name].add(path)
                    if init != path:  # importing a module runs the packages around it
                        out[init].add(path)
        for path, fact in facts.items():
            for module in fact["imports"]:
                for target in index.files(module, "python", path):
                    out[target].add(path)
            # named in a string or config: a framework may load it and anything below it
            for name in fact["strings"]:
                targets = set(index.files(name, "python", path)) if "." in name else set()
                last = name.rsplit(".", 1)[-1]
                for init in (p for p in targets.copy() if p.endswith("__init__.py")):
                    targets |= packages.get(PurePosixPath(init).parent.name, set())
                if "." not in name:
                    targets |= packages.get(last, set())
                for target in targets:
                    out[target].add(path)
        return out

    def _visibility(self, paths: list[str]) -> None:
        """For each file, a bit mask of itself and every file whose import runs it."""
        at = {p: k for k, p in enumerate(paths)}
        adj = [[at[q] for q in self.importers.get(p, ()) if q in at] for p in paths]
        masks = [0] * len(paths)
        for comp in tarjan(len(paths), adj):  # importers are finished first
            mask = 0
            for v in comp:
                mask |= 1 << v
                for w in adj[v]:
                    mask |= masks[w]
            for v in comp:
                masks[v] = mask
        self.files = paths
        self.bit = {p: 1 << k for p, k in at.items()}
        self.masks = dict(zip(paths, masks, strict=True))
        self.test_mask = 0
        for p in paths:
            if p.endswith(_CONFIG) or self.is_test(p):
                self.test_mask |= self.bit[p]

    def dynamic_tests(self) -> str | None:
        """A test module or conftest (or a module star-imported into one) whose names are made
        at run time, so what pytest collects there is unknown; None if there is none."""
        todo = [p for p, fact in self._facts.items() if fact.get("mutates")]
        seen = set(todo)
        while todo:
            path = todo.pop()
            if self.is_test(path) or PurePosixPath(path).name == "conftest.py":
                return path
            for user in self.importers.get(path, ()):
                froms = self._facts.get(user, {}).get("froms", ())
                if user not in seen and any(
                    name == "*" and path in self._index.files(module, "python", user)
                    for module, name, _ in froms
                ):
                    seen.add(user)
                    todo.append(user)
        return None

    def collected_as(self, path: str, name: str) -> set[tuple[str, str]]:
        """(test module, name) under which pytest collects `name` of `path` again, because that
        module imports it: `from x import *`, `from x import name`, or an alias of either."""
        seen = {(path, name)}
        todo = [(path, name)]
        while todo:
            source, bound = todo.pop()
            for user in self.importers.get(source, ()):
                fact = self._facts.get(user, {})
                taken = {b for a, b, _ in fact.get("binds", ()) if a == bound}
                for module, wanted, local in fact.get("froms", ()):
                    if wanted != bound and (wanted != "*" or bound.startswith("_")):
                        continue
                    if source in self._index.files(module, "python", user):
                        taken.add(bound if wanted == "*" else local)
                for found in {(user, t) for t in taken} - seen:
                    seen.add(found)
                    todo.append(found)
        return {(p, n) for p, n in seen if p != path and self.is_test(p)}

    def visible(self, path: str) -> int:
        """Mask of the files that can see `path`'s module level; -1 (all) when not Python."""
        return self.masks.get(path, 0) if path.endswith((".py", ".pyi")) else _ALL

    def files_in(self, mask: int) -> list[str]:
        """The files of a mask."""
        return [self.files[k] for k, c in enumerate(reversed(bin(mask))) if c == "1"]

    # ── classes ─────────────────────────────────────────
    def _hierarchy(self, facts: dict[str, dict[str, Any]]) -> None:
        bases: dict[str, set[str]] = defaultdict(set)
        self.methods: set[tuple[str, str]] = set()  # (class, method)
        for f in self.functions:
            if f.class_name:
                bases[f.class_name].update(_base(b) for b in f.class_bases)
                self.methods.add((f.class_name, f.function_name))
        for path, fact in facts.items():
            for name, written in fact["classes"]:
                bases[name].update(written)
                for b in written:
                    self.test_classes[b].add((path, name))
        self.children: dict[str, set[str]] = defaultdict(set)
        root: dict[str, str] = {c: c for c in bases}

        def find(c: str) -> str:
            while root[c] != c:
                root[c] = c = root[root[c]]
            return c

        external: deque[str] = deque()
        for cls, written in bases.items():
            for b in written - {cls}:
                if b in bases:
                    self.children[b].add(cls)
                    root[find(cls)] = find(b)
                elif b not in _TRANSPARENT_BASES:
                    external.append(cls)
        self.component = {c: find(c) for c in bases}
        self.family_methods = {(self.component[c], m) for c, m in self.methods}
        # a class with a base outside the project: that base may call any of its methods
        self.external: set[str] = set()
        while external:
            cls = external.popleft()
            if cls not in self.external:
                self.external.add(cls)
                external.extend(self.children.get(cls, ()))

    @functools.cache  # noqa: B019 - an instance lives for one selection
    def descendants(self, cls: str) -> set[str]:
        """`cls` and every class deriving from it."""
        seen, todo = {cls}, [cls]
        while todo:
            for sub in self.children.get(todo.pop(), ()):
                if sub not in seen:
                    seen.add(sub)
                    todo.append(sub)
        return seen

    # ── assembly ────────────────────────────────────────
    def subclass_tests(self, cls: str) -> list[tuple[str, str]]:
        """(file, class) of every class deriving from `cls` that a file declares."""
        if cls not in self._subclass_tests:
            if not self._declared:
                for subs in self.test_classes.values():
                    for path, name in subs:
                        self._declared[name].add(path)
            self._subclass_tests[cls] = [
                (path, sub)
                for sub in self.descendants(cls) - {cls}
                for path in self._declared.get(sub, ())
            ]
        return self._subclass_tests[cls]

    def _outside(self, ext: str) -> bool:
        return bool(ext) and ext not in self._parts

    def _unit(self, i: int, f: ParsedFunction, facts: list[Any]) -> None:
        mentions, prefixes, computed, spawns, aliases = facts
        lang = _link_lang(f.language)
        family = self.component.get(f.class_name, "")
        for recv, name, ext in mentions:
            if self._outside(ext):
                continue
            own = recv not in ("", ".") and (family, name) in self.family_methods
            if own:
                self.self_attr[(lang, family, name)].add(i)
            elif recv == "__super__":
                continue
            elif recv:
                self.attr[(lang, name)].add(i)
            else:
                self.bare[(lang, name)].add(i)
        for prefix in prefixes:
            self.prefixes[(lang, prefix)].add(i)
        if computed or spawns == 2 or (spawns == 1 and self.is_test(f.file_path)):
            self.unbounded[i] = computed or "a spawned process"
        for alias in aliases:
            self.alias[(lang, f.function_name)].add((alias, ""))

    def _module(self, path: str, facts: dict[str, Any]) -> None:
        if facts["module"] is None:
            return
        language = facts.get("language", "python")
        unit = len(self.functions) + len(self.modules)
        lang = _link_lang(language)
        self.modules.append(_Module(path, language))
        for recv, name, ext in facts["module"]:
            if not self._outside(ext):
                (self.attr if recv else self.bare)[(lang, name)].add(unit)
        for source, target, ext in facts["binds"]:
            if not self._outside(ext):
                self.alias[(lang, source)].add((target, path))

    # ── reverse walk ────────────────────────────────────
    @functools.cache  # noqa: B019 - an instance lives for one selection
    def _spellings(self, lang: str, name: str) -> dict[str, int]:
        """`name` and every module-level name bound to it, each with the mask of the files that
        can see it: a binding is only visible where its module is imported."""
        seen = {name: _ALL}
        todo = [name]
        while todo:
            word = todo.pop()
            for bound, path in self.alias.get((lang, word), ()):
                old = seen.get(bound, 0)
                new = old | (self.visible(path) if path else _ALL)
                if new != old:
                    seen[bound] = new
                    todo.append(bound)
        return seen

    def _orphan(self, path: str) -> bool:
        """A Python non-test module that no file imports or names. Computed imports of it are
        covered: their units are unbounded, and a change reaching no test runs everything."""
        return (
            path.endswith((".py", ".pyi"))
            and not self.is_test(path)
            and PurePosixPath(path).name != "conftest.py"
            and not self.importers.get(path, set()) - {path}
        )

    def language(self, i: int) -> str:
        """Link language of unit `i`."""
        if i < len(self.functions):
            return _link_lang(self.functions[i].language)
        return _link_lang(self.modules[i - len(self.functions)].language)

    def computed(self, starts: Iterable[int]) -> list[int]:
        """Units computing names at run time that could run one of the functions `starts`: the
        same language, and (for Python) code that a test, conftest or test config can import."""
        langs = {self.language(i) for i in starts}
        return [
            i
            for i in self.unbounded
            if _link_lang(self.functions[i].language) in langs
            and self.visible(self.path_of(i)) & self.test_mask
        ]

    def path_of(self, i: int) -> str:
        """File of unit `i` (a function or a module's top-level code)."""
        if i < len(self.functions):
            return self.functions[i].file_path
        return self.modules[i - len(self.functions)].path

    def _users(
        self, index: dict[tuple[str, str], set[int]], lang: str, word: str, files: int
    ) -> Iterable[int]:
        users = index.get((lang, word), set())
        if files == _ALL:
            return users
        if (allowed := self._in_files.get(files)) is None:
            allowed = self._in_files[files] = {
                u for path in self.files_in(files) for u in self._units_of.get(path, ())
            }
        return users & allowed

    def referrers(self, i: int, done: set[tuple[object, ...]]) -> Iterator[Iterable[int]]:
        """Groups of units that may run function `i`, skipping name lookups already in `done`."""
        f = self.functions[i]
        lang, name, cls = _link_lang(f.language), f.function_name, f.class_name
        fixture = any("fixture" in d for d in f.decorators)
        free = not cls or fixture or lang in _IMPLICIT_THIS

        def once(*key: object) -> bool:
            if key in done:
                return False
            done.add(key)
            return True

        yield self.callers.get(i, ())
        if not cls and i in self.enclosing:
            # a local of the outer function: nothing gets hold of it without running that one
            yield (self.enclosing[i],)
            return
        if self._orphan(f.file_path):  # never loaded, so nothing outside can look it up
            here = {*self.bare.get((lang, name), ()), *self.attr.get((lang, name), ())}
            here |= self.self_attr.get((lang, self.component.get(cls, ""), name), set())
            yield [u for u in here if self.path_of(u) == f.file_path]
            return
        for word, files in self._spellings(lang, name).items():
            seen_by = files
            if once("attr", lang, word, seen_by):
                yield self._users(self.attr, lang, word, files)
            if word == name and lang == "python" and not fixture:
                # a bare name is in scope only where the defining module was imported
                files = self.visible(f.file_path)
                seen_by = files
            if (free or word != name) and once("bare", lang, word, seen_by):
                yield self._users(self.bare, lang, word, files)
        if cls and once("self", lang, cls, name):
            # `self.m()` in class A reaches B.m only if one object can be both an A and a B
            mine = self.descendants(cls)
            yield [
                u
                for u in self.self_attr.get((lang, self.component[cls], name), ())
                if self.descendants(self.functions[u].class_name) & mine
            ]
        if once("prefix", lang, name):
            for (plang, prefix), users in self.prefixes.items():
                if plang == lang and name.startswith(prefix):
                    yield users
        dunder = name.startswith("__") and name.endswith("__")
        if cls and (dunder or cls in self.external or name in (cls, "constructor")):
            code_only = dunder and name not in _INIT  # importing a module does not call these
            first_module = len(self.functions)
            kind = "dunder" if code_only else "class"
            if not once(kind, lang, "class", cls):
                return
            for sub in self.descendants(cls):
                if not once(kind, lang, "sub", sub):
                    continue
                for word, files in self._spellings(lang, sub).items():
                    for index in (self.bare, self.attr):
                        if not once(kind, lang, "word", word, files, id(index)):
                            continue
                        if found := self._users(index, lang, word, files):
                            yield [u for u in found if u < first_module] if code_only else found

    def walk(self, starts: Iterable[int], stop: Callable[[int], bool] | None = None) -> set[int]:
        """Every unit that may reach `starts`; returns early once `stop` accepts one."""
        seen = set(starts)
        todo = deque(seen)
        done: set[tuple[object, ...]] = set()
        while todo:
            i = todo.popleft()
            if stop is not None and stop(i):
                break
            if i < len(self.functions):  # module code is an end point
                for units in self.referrers(i, done):
                    new = set(units) - seen
                    seen |= new
                    todo.extend(new)
        return seen

    # ── pytest / xunit wiring ───────────────────────────
    def scope_of(self, i: int) -> str | None:
        """Path prefix whose tests all run unit `i` without naming it; "" means every test,
        None means it runs only when something refers to it."""
        if i >= len(self.functions):
            path = self.modules[i - len(self.functions)].path
            return self.test_scope(path)
        f = self.functions[i]
        name = f.function_name
        autouse = any("autouse" in d and "fixture" in d for d in f.decorators)
        hook = PurePosixPath(f.file_path).name == "conftest.py" and name.startswith("pytest_")
        if autouse or hook:
            return self.test_scope(f.file_path)
        if _SETUP.match(name) or (not f.class_name and name.startswith("__")):
            return self.test_scope(f.file_path)
        if f.language == "go" and name == "init":
            return ""
        return None

    def applies_on_import(self, i: int) -> bool:
        """True for a function pytest runs in any module that imports it, not only its own: an
        autouse fixture, a hook, or a module-level setup/teardown function."""
        f = self.functions[i]
        return (
            any("autouse" in d and "fixture" in d for d in f.decorators)
            or f.function_name.startswith("pytest_")
            or (not f.class_name and bool(_SETUP.match(f.function_name)))
        )

    @staticmethod
    def test_scope(path: str) -> str:
        """Path prefix of the tests that importing `path` (a test file or conftest) serves."""
        if path.endswith(_CONFIG):
            return ""
        pure = PurePosixPath(path)
        if pure.name == "conftest.py":
            return f"{pure.parent}/"
        return path


def _enclosing(functions: list[ParsedFunction]) -> dict[int, int]:
    """Function index -> index of the innermost function lexically around it."""
    by_file: dict[str, list[int]] = defaultdict(list)
    for i, f in enumerate(functions):
        by_file[f.file_path].append(i)
    out: dict[int, int] = {}
    for idxs in by_file.values():
        stack: list[int] = []
        for i in sorted(idxs, key=lambda i: (functions[i].start_line, -functions[i].end_line)):
            f = functions[i]
            while stack and functions[stack[-1]].end_line < f.end_line:
                stack.pop()
            if stack and functions[stack[-1]].start_line < f.start_line:
                out[i] = stack[-1]
            stack.append(i)
    return out


def _bound(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[set[str], set[str]]:
    """(parameters, names bound by a statement of its own scope) of a function."""
    a = node.args
    every = [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]
    bound: set[str] = set()
    shared: set[str] = set()  # declared global / nonlocal
    todo: list[ast.AST] = list(node.body)
    while todo:
        sub = todo.pop()
        if isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            bound.add(sub.name)
            continue
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            bound.add(sub.id)
        elif isinstance(sub, ast.Global | ast.Nonlocal):
            shared.update(sub.names)
        todo.extend(ast.iter_child_nodes(sub))
    return {p.arg for p in every if p is not None}, bound - shared


def _statements(node: ast.AST) -> Iterator[ast.AST]:
    """Every statement, without visiting expressions."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.stmt | ast.excepthandler | ast.match_case):
            yield child
            yield from _statements(child)


def _parse(text: str) -> ast.Module:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return ast.Module(body=[], type_ignores=[])  # unparsable files are reported as failed
