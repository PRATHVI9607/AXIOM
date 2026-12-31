"""May-reach relation for static test selection: over-approximates every way code can be run."""

# The resolved call graph is precise and therefore incomplete. A test may only be dropped when
# nothing it runs could reach the change, so here a unit "may reach" a function when it merely
# names it (call, value, string, fixture parameter), names its class (implicit methods), or
# names something bound to it at module level. Code that computes names at run time reaches all.

from __future__ import annotations

import ast
import functools
import re
import sys
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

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


class MayReach:
    """Who may run whom. `referrers(i)` are the units that could run function `i`."""

    def __init__(
        self,
        functions: list[ParsedFunction],
        edges: Iterable[tuple[str, str]],
        sources: dict[str, str],
        is_test: Callable[[str], bool],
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
        self.unbounded: set[int] = set()
        self.test_classes: dict[str, set[tuple[str, str]]] = defaultdict(set)  # base -> (file, cls)
        self._parts = {
            part
            for path in {f.file_path for f in functions} | set(sources)
            for part in (*PurePosixPath(path).parts, PurePosixPath(path).stem)
        }
        self._file_imports = {f.file_path: f.imports for f in functions}
        trees = {p: _parse(t) for p, t in sources.items() if p.endswith((".py", ".pyi"))}
        self._hierarchy(trees)
        self.scopes = {  # (file, line of `def`) -> (parameters, other names bound inside)
            (path, node.lineno): _bound(node)
            for path, tree in trees.items()
            for node in _statements(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        for i, f in enumerate(functions):
            self._unit(i, f, sources.get(f.file_path, ""))
        self.importers = self._import_graph(sources, trees)
        self._visibility(sorted({f.file_path for f in functions} | set(sources)))
        self.enclosing = _enclosing(functions)
        self.by_file_name = {(f.file_path, f.function_name): i for i, f in enumerate(functions)}
        for path, text in sources.items():
            if path in trees:
                self._python_module(path, trees[path])
            else:
                self._other_module(path, text)

    # ── imports ─────────────────────────────────────────
    def _import_graph(
        self, sources: dict[str, str], trees: dict[str, ast.Module]
    ) -> dict[str, set[str]]:
        """Python file -> files whose import (or dotted-path string) runs it."""
        index = ModuleIndex(sources)
        out: dict[str, set[str]] = defaultdict(set)
        inits = {
            str(PurePosixPath(p).parent): p for p in trees if PurePosixPath(p).name == "__init__.py"
        }
        packages: dict[str, set[str]] = defaultdict(set)  # package name -> every file below it
        for path in trees:
            for folder in PurePosixPath(path).parents:
                if init := inits.get(str(folder)):
                    packages[folder.name].add(path)
                    if init != path:  # importing a module runs the packages around it
                        out[init].add(path)
        for path, text in sources.items():
            written: set[str] = set()
            tree = trees.get(path)
            if tree is None and not path.endswith(_CONFIG):
                continue
            for node in _statements(tree) if tree else ():
                if isinstance(node, ast.Import):
                    written.update(a.name for a in node.names)
                elif isinstance(node, ast.ImportFrom):
                    base = "." * node.level + (node.module or "")
                    written.add(base)
                    glue = "" if base.endswith(".") else "."
                    written.update(f"{base}{glue}{a.name}" for a in node.names if a.name != "*")
            for module in written:
                for target in index.files(module, "python", path):
                    out[target].add(path)
            # named in a string or config: a framework may load it and anything below it
            for name in set(_DOTTED_STRING.findall(text) if tree else _DOTTED.findall(text)):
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

    def visible(self, path: str) -> int:
        """Mask of the files that can see `path`'s module level; -1 (all) when not Python."""
        return self.masks.get(path, 0) if path.endswith((".py", ".pyi")) else _ALL

    def files_in(self, mask: int) -> list[str]:
        """The files of a mask."""
        return [self.files[k] for k, c in enumerate(reversed(bin(mask))) if c == "1"]

    # ── classes ─────────────────────────────────────────
    def _hierarchy(self, trees: dict[str, ast.Module]) -> None:
        bases: dict[str, set[str]] = defaultdict(set)
        self.methods: set[tuple[str, str]] = set()  # (class, method)
        for f in self.functions:
            if f.class_name:
                bases[f.class_name].update(_base(b) for b in f.class_bases)
                self.methods.add((f.class_name, f.function_name))
        for path, tree in trees.items():
            for node in _statements(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                written = {_base(ast.unparse(b)) for b in node.bases}
                bases[node.name].update(written)
                for b in written:
                    self.test_classes[b].add((path, node.name))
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

    # ── mentions ────────────────────────────────────────
    def _outside(self, path: str, head: str) -> bool:
        """`head` is an imported module or symbol from outside the project."""
        target = self._file_imports.get(path, {}).get(head, "")
        if target.split(".")[0] in sys.stdlib_module_names:
            return True
        return (
            bool(target) and not target.startswith(".") and target.split(".")[0] not in self._parts
        )

    def _mentions(self, code: str, path: str, language: str) -> Iterator[tuple[str, str]]:
        """(receiver, name) of every name in `code`: "" bare, "." unknown, or self/cls/this."""
        lex = _PY_LEX if language == "python" else _LEX
        for m in lex.finditer(code):
            if (text := m["str"]) is not None:
                if "f" in (m["prefix"] or "").lower() or text.startswith("`"):
                    for inner in re.findall(r"\{([^{}]*)\}", text):
                        yield from self._mentions(inner, path, language)
                body = text.strip("\"'`")
                if _NAMELIKE.fullmatch(body):  # getattr / registry / dotted-path strings
                    for word in _WORD.findall(body):
                        yield ".", word
                        yield "", word
            elif m["chain"]:
                parts = [p.strip(" \t\n?") for p in m["chain"].split(".")]
                if not m["dot"] and len(parts) == 1 and _ASSIGNED.match(code, m.end()):
                    continue  # `name = ..` / `f(name=..)` writes a name, it does not use one
                if not m["dot"]:
                    if language == "python" and len(parts) > 1 and self._outside(path, parts[0]):
                        continue
                    yield "", parts[0]
                    if target := self._file_imports.get(path, {}).get(parts[0]):
                        yield "", re.split(r"[./:]", target)[-1]  # `import x as y`
                for k, name in enumerate(parts[0 if m["dot"] else 1 :]):
                    own = not m["dot"] and k == 0 and parts[0] in _SELF
                    yield parts[0] if own else ".", name

    def _unit(self, i: int, f: ParsedFunction, file_text: str) -> None:
        lang = _link_lang(f.language)
        code = "\n".join([*f.decorators, f.source_text or ""])
        cls = f.class_name
        # `super().name` dispatches inside the hierarchy, or to a base outside the project
        text = _SUPER.sub("__super__.", _HEADER.sub(" ", code))
        # a parameter is a local, except where the framework injects it by name (fixtures)
        fixture = any("fixture" in d for d in f.decorators)
        injected = fixture or f.function_name.startswith("test")
        params, bound = self.scopes.get((f.file_path, f.start_line), (set(), set()))
        local = bound if injected else params | bound
        for recv, name in self._mentions(text, f.file_path, f.language):
            if not recv and name in local:
                continue
            if recv == "__super__":
                if (self.component.get(cls, ""), name) in self.family_methods:
                    self.self_attr[(lang, self.component[cls], name)].add(i)
            elif name == "__super__":
                continue
            elif not recv:
                self.bare[(lang, name)].add(i)
            elif recv != "." and (self.component.get(cls, ""), name) in self.family_methods:
                self.self_attr[(lang, self.component[cls], name)].add(i)
            else:
                self.attr[(lang, name)].add(i)
        computed = False
        if "getattr" in code:
            for match in _GETATTR.finditer(code):
                name = match["name"].strip()
                if found := _PREFIX.match(name):
                    self.prefixes[(lang, found[1] or found[2])].add(i)
                elif (
                    not _WHOLE.match(name)
                    or (name in params and f.function_name not in _FORWARDERS)
                    or _composed(name, file_text or code)
                ):
                    computed = True
        spawns = _SPAWNS.search(code) and (self.is_test(f.file_path) or _RUNS_PYTHON.search(code))
        if (
            computed
            or spawns
            or _UNBOUNDED.search(code)
            or (lang == "javascript" and _JS_UNBOUNDED.search(code))
        ):
            self.unbounded.add(i)
        for line in f.decorators:
            if "fixture" in line and (named := re.search(r"""\bname\s*=\s*["'](\w+)""", line)):
                self.alias[(lang, f.function_name)].add((named[1], ""))

    # ── module level ────────────────────────────────────
    def _module(self, path: str, language: str, called: Iterable[tuple[str, str]]) -> None:
        unit = len(self.functions) + len(self.modules)
        lang = _link_lang(language)
        self.modules.append(_Module(path, language))
        for recv, name in called:
            (self.attr if recv else self.bare)[(lang, name)].add(unit)

    def _python_module(self, path: str, tree: ast.Module) -> None:
        called: set[tuple[str, str]] = set()

        def names(node: ast.AST) -> Iterator[tuple[str, str]]:
            return self._mentions(ast.unparse(node), path, "python")

        def bind(source: str, target: str) -> None:
            if source != target:
                self.alias[("python", source)].add((target, path))

        def register(decorator: ast.expr, bound: str) -> None:
            """A decorator may keep `bound` somewhere: on its object or in a global it uses."""
            head = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(head, ast.Attribute):
                owner = ast.unparse(head.value).split(".")[0]
                if self._outside(path, owner):
                    return  # `@t.overload`, `@pytest.mark.x`: nothing of ours keeps it
                imported = self._file_imports.get(path, {}).get(owner)
                if owner in module_names or (imported and imported.rsplit(".", 1)[-1] == owner):
                    if owner in module_names:
                        bind(bound, owner)
                    return
                bind(bound, owner)
            elif isinstance(head, ast.Name):
                i = self.by_file_name.get((path, head.id))
                if i is not None:
                    for used in _WORD.findall(self.functions[i].source_text):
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
                    for _, source in names(node.value):
                        for target in bound:
                            bind(source, target)
                elif not isinstance(node, ast.Import | ast.ImportFrom):
                    run(node)
                    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                        call = node.value
                        owners = [w for w in _WORD.findall(ast.unparse(call.func))[:1]]
                        for arg in (*call.args, *(k.value for k in call.keywords)):
                            for _, source in names(arg):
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
        self._module(path, "python", called)

    def _other_module(self, path: str, text: str) -> None:
        language = EXT_TO_LANG.get(PurePosixPath(path).suffix.lower())
        if not language:
            return
        inside = [(f.start_line, f.end_line) for f in self.functions if f.file_path == path]
        rest = "\n".join(
            line
            for n, line in enumerate(text.splitlines(), 1)
            if not any(a <= n <= b for a, b in inside)
        )
        rest = re.sub(r"(?m)^\s*(?:import|export\s+\{|package|using|#include)\b.*$", "", rest)
        self._module(path, language, self._mentions(rest, path, language))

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

    def computed(self, starts: Iterable[int]) -> list[int]:
        """Units computing names at run time that could run one of the functions `starts`: the
        same language, and (for Python) code that a test, conftest or test config can import."""
        langs = {_link_lang(self.functions[i].language) for i in starts}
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
        users = index.get((lang, word), ())
        if files == _ALL:
            return users
        return [u for u in users if files & self.bit.get(self.path_of(u), 0)]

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
        if cls and once("self", lang, self.component[cls], name):
            yield self.self_attr.get((lang, self.component[cls], name), ())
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
                        found = self._users(index, lang, word, files)
                        if found and once(kind, lang, "word", word, files, id(index)):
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
