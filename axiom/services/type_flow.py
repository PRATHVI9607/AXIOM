"""Flow-insensitive type propagation over Python bodies: which class is each receiver."""

from __future__ import annotations

import ast
import builtins
import re
import warnings
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from axiom.services.ast_service import ParsedFunction
from axiom.services.module_paths import split_target
from axiom.services.resolve_cache import Keys, Tracked, TrackedSet

_MAX_DEPTH = 8
_ATTR_RE = re.compile(r"\.\s*(\w+)")
_DECORATED_RE = re.compile(r"\n[ \t]+@[A-Za-z_]")
_OWNER_RE = re.compile(r"\b(\w+)\.")
_SELF_SET_RE = re.compile(r"\bself\.\w+\s*[:=,)]")
_PROPERTY = ("property", "cached_property", "abc.abstractproperty", "functools.cached_property")
_GENERATORS = ("Iterator", "Iterable", "Generator", "AsyncIterator", "AsyncGenerator")
_SEQUENCES = frozenset(
    {"list", "List", "set", "Set", "frozenset", "FrozenSet", "Sequence", "MutableSequence"}
    | {"AbstractSet", "MutableSet", "Collection", "deque", "Deque", "tuple", "Tuple"}
    | {*_GENERATORS, "AsyncIterable"}
)
_MAPPINGS = frozenset(
    {"dict", "Dict", "Mapping", "MutableMapping", "defaultdict", "DefaultDict", "OrderedDict"}
)
_SAME_ITEMS = frozenset({"list", "tuple", "set", "frozenset", "sorted", "reversed", "iter"})
_HOLDER_METHODS = frozenset({"pop", "popleft", "get", "setdefault", "values", "copy"})
_BUILTINS = frozenset(dir(builtins))
_Def = ast.FunctionDef | ast.AsyncFunctionDef
_CONTEXT = frozenset({"__enter__", "__exit__", "__aenter__", "__aexit__"})
_MAX_TYPES = 4  # a receiver that may be more classes than this proves nothing
# What the syntax itself calls: builtin -> the method of its arguments.
_BUILTIN_CALLS = {
    "len": "__len__", "str": "__str__", "print": "__str__", "repr": "__repr__",
    "bool": "__bool__", "int": "__int__", "float": "__float__", "hash": "__hash__",
    "next": "__next__", "abs": "__abs__",
    **dict.fromkeys(
        ("iter", "list", "tuple", "set", "frozenset", "dict", "sorted", "sum", "any", "all",
         "min", "max", "enumerate", "zip", "map", "filter"), "__iter__",
    ),
}  # fmt: skip
_SUBSCRIPTS: dict[type, str] = {
    ast.Load: "__getitem__", ast.Store: "__setitem__", ast.Del: "__delitem__",
}  # fmt: skip
_OPERATORS: dict[type, str] = {
    ast.Add: "__add__", ast.Sub: "__sub__", ast.Mult: "__mul__", ast.Div: "__truediv__",
    ast.FloorDiv: "__floordiv__", ast.Mod: "__mod__", ast.Pow: "__pow__", ast.BitOr: "__or__",
    ast.BitAnd: "__and__", ast.BitXor: "__xor__", ast.LShift: "__lshift__",
    ast.RShift: "__rshift__", ast.MatMult: "__matmul__", ast.Eq: "__eq__", ast.NotEq: "__ne__",
    ast.Lt: "__lt__", ast.LtE: "__le__", ast.Gt: "__gt__", ast.GtE: "__ge__",
}  # fmt: skip
# What runs when the class has no such method.
_FALLBACK = {
    "__bool__": "__len__", "__str__": "__repr__", "__ne__": "__eq__", "__contains__": "__iter__",
    "__deepcopy__": "__reduce_ex__", "__copy__": "__reduce_ex__",
    **{f"__i{n[2:]}": n for n in _OPERATORS.values()},
}  # fmt: skip
# Calls that hash every item of what they are given, or compare the items.
_HASHING = {"set": "__hash__", "frozenset": "__hash__", "sorted": "__lt__"}
_COPIES = {"copy.copy": "__copy__", "copy.deepcopy": "__deepcopy__"}
# Methods of builtin containers that hash or compare their first argument.
_KEYED = {
    **dict.fromkeys(("add", "discard", "get", "setdefault"), "__hash__"),
    **dict.fromkeys(("index", "remove", "count"), "__eq__"),
}
_TRUTH = re.compile(r"\b(?:if|while|and|or|not|assert)\b|\bbool\(")
# dunder -> what a body that runs it must contain
_IMPLICIT = {
    "__iter__": re.compile(r"\bfor\b|\byield\s+from\b|\b(?:iter|list|tuple|set|frozenset|dict"
                           r"|sorted|sum|any|all|min|max|enumerate|zip|map|filter)\("),
    "__aiter__": re.compile(r"\basync\s+for\b"),
    "__contains__": re.compile(r"\bin\b"),
    **{n: re.compile(rf"\b{b}\(") for b, n in _BUILTIN_CALLS.items() if n != "__iter__"},
    "__str__": re.compile(r"\b(?:str|print|format)\(|\{|%"),
    "__repr__": re.compile(r"\b(?:repr|str|print|format)\(|\{|%"),
    "__bool__": _TRUTH,
    "__len__": re.compile(rf"{_TRUTH.pattern}|\blen\("),
    "__hash__": re.compile(r"\w\[|\bin\b|\b(?:set|frozenset|add|discard|get|setdefault)\("),
    **{n: re.compile(r"copy\(") for n in _COPIES.values()},
    **dict.fromkeys(_SUBSCRIPTS.values(), re.compile(r"[\w)\]]\[")),
    **dict.fromkeys(
        (n for op in _OPERATORS.values() for n in (op, f"__r{op[2:]}", f"__i{op[2:]}")),
        re.compile(r"[-+*/%|&^@<>]|==|!=|\b(?:sorted|index|remove|count)\("),
    ),
}  # fmt: skip
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


class Value(NamedTuple):
    """What an expression is: an `inst`ance or the `class` itself (`where` = file, `name` =
    class), a `super` proxy, a `func`tion (`name` = its index), a `module`, a `union`
    (`name` = the values it may be), or a container: `items` and `map` (`name` = the item, and
    the value of a key)."""

    kind: str
    where: str
    name: Any
    built: bool = False  # constructed here by name: exactly this class, never a subclass

    def __eq__(self, other: object) -> bool:  # `built` does not make it another type
        return isinstance(other, Value) and self[:3] == other[:3]

    def __ne__(self, other: object) -> bool:
        return not self == other

    def __hash__(self) -> int:
        return hash(self[:3])


def parts(value: Value | None) -> tuple[Value, ...]:
    """The single values `value` may be."""
    if value is None:
        return ()
    return value.name if value.kind == "union" else (value,)


def join(values: Any) -> Value | None:
    """The one value, or the small union, of the known `values`; None beyond the cap."""
    flat = {p for v in values for p in parts(v)}
    if len(flat) < 2:
        return flat.pop() if flat else None
    if len(flat) > _MAX_TYPES:
        return None
    ordered = sorted(flat, key=lambda v: (v.kind, v.where, str(v.name)))
    return Value("union", "", tuple(ordered))


def as_classes(value: Value | None) -> Value | None:
    """The classes whose instances `value` is."""
    return join(Value("class", p.where, p.name) for p in parts(value) if p.kind == "inst")


def item(value: Value | None, kind: str = "items") -> Value | None:
    """What a container holds: an item of a sequence, or the value of a key for `map`."""
    return join(p.name for p in parts(value) if p.kind == kind)


def holder(kind: str, held: Value | None) -> Value | None:
    """The container of `held`."""
    return Value(kind, "", held) if held else None


def agreement(values: set[Value | None]) -> Value | None:
    """`join` where one unknown value makes the whole unknown."""
    return None if None in values else join(values)


class Frame(NamedTuple):
    """One function body: its name bindings and the frame lexically around it."""

    fn: int  # index of the function
    node: _Def
    bindings: dict[str, list[tuple[str, Any]]]
    outer: Frame | None


# Child fields that can hold something this module reads: `ctx`, operators and names cannot.
_LEAF_FIELDS = frozenset(
    {"ctx", "op", "ops", "id", "attr", "arg", "name", "kind", "asname", "type_comment"}
)
_FIELDS: dict[type, tuple[str, ...]] = {}
# The node types some pass reads; the others are only walked through.
_KEPT = frozenset(
    {
        *_SCOPES, ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor,
        ast.comprehension, ast.withitem, ast.Import, ast.ImportFrom, ast.Yield, ast.Return,
        ast.Call, ast.With, ast.AsyncWith, ast.Attribute, ast.Subscript, ast.Compare, ast.BinOp,
        ast.FormattedValue, ast.If, ast.IfExp, ast.While, ast.BoolOp, ast.UnaryOp, ast.Assert,
        ast.AugAssign, ast.YieldFrom, ast.Await,
    }
)  # fmt: skip
_SKIPPED = frozenset(
    {ast.Name, ast.Constant, ast.Pass, ast.alias, ast.Break, ast.Continue, str, int, bytes}
)


def _walk(node: ast.AST) -> list[ast.AST]:
    """The `_KEPT` nodes of a body, without the bodies of nested functions and classes
    (hand-rolled: `ast.iter_child_nodes` costs several times as much, in the hot loop)."""
    out: list[ast.AST] = []
    todo: list[Any] = [*node.body, node.args] if isinstance(node, _Def) else [node]
    while todo:
        n = todo.pop()
        kind = type(n)
        if kind in _KEPT:
            out.append(n)
            if kind in _SCOPES:
                if kind is not ast.Lambda:
                    todo += n.decorator_list  # evaluated in the enclosing function
                continue
        fields = _FIELDS.get(kind)
        if fields is None:
            fields = _FIELDS[kind] = tuple(f for f in kind._fields if f not in _LEAF_FIELDS)
        for name in fields:
            value = getattr(n, name, None)
            if type(value) is list:
                for child in value:
                    if child is not None and type(child) not in _SKIPPED:
                        todo.append(child)
            elif value is not None and type(value) not in _SKIPPED:
                todo.append(value)
    return out


def _bindings(node: _Def, nodes: list[ast.AST]) -> dict[str, list[tuple[str, Any]]]:
    """name -> every way the body binds it."""
    out: dict[str, list[tuple[str, Any]]] = {}

    def add(target: ast.AST, how: str, what: Any) -> None:
        if isinstance(target, ast.Name):
            out.setdefault(target.id, []).append((how, what))
        elif isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
            for child in ast.iter_child_nodes(target):
                add(child, "unknown", None)

    def loop(target: ast.AST, source: ast.expr) -> None:
        """`for target in source`, also over `enumerate(xs)` and `d.items()`."""
        pair = isinstance(target, ast.Tuple) and len(target.elts) == 2
        if pair and isinstance(source, ast.Call):
            first, second = target.elts  # type: ignore[attr-defined]
            if _dotted(source.func) == "enumerate" and source.args:
                add(first, "unknown", None)
                return loop(second, source.args[0])
            if isinstance(source.func, ast.Attribute) and source.func.attr == "items":
                add(first, "unknown", None)
                return add(second, "held", source.func.value)
        add(target, "item", source)

    a = node.args
    for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg):
        if arg is not None:
            star = arg is a.vararg or arg is a.kwarg
            how = "unknown" if star else "ann" if arg.annotation else "param"
            out.setdefault(arg.arg, []).append((how, arg.annotation))
    for n in nodes:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                add(t, "expr", n.value)
        elif isinstance(n, ast.AnnAssign):
            add(n.target, "ann", n.annotation)
        elif isinstance(n, ast.NamedExpr):
            add(n.target, "expr", n.value)
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            loop(n.target, n.iter)
        elif isinstance(n, ast.withitem) and n.optional_vars is not None:
            add(n.optional_vars, "enter", n.context_expr)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(n.name, []).append(("def", n))
        elif isinstance(n, ast.ClassDef):
            out.setdefault(n.name, []).append(("class", n))
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for alias in n.names:
                bound = alias.asname or alias.name.split(".")[0]
                if isinstance(n, ast.Import):
                    target = alias.name if alias.asname else bound
                else:
                    target = "." * n.level + (f"{n.module}." if n.module else "") + alias.name
                out.setdefault(bound, []).append(("import", target))
    return out


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


class TypeFlow:
    """Adds the edges of `x.name` where the class of `x` follows from the code: constructors,
    return annotations and returns, `self.attr` assignments, properties, `with`, decorators and
    pytest fixtures. All bindings of a name must agree."""

    def __init__(self, resolver: Any) -> None:
        self.r = resolver
        self.functions: list[ParsedFunction] = resolver.functions
        self.trees: dict[int, _Def | None] = {}
        self.frames: dict[int, Frame | None] = {}
        self.walked: dict[int, list[ast.AST]] = {}
        self.attrs: dict[tuple[str, str], dict[str, list[tuple[int, str, Any]]]] = {}
        self.modules: dict[tuple[str, str], list[str]] = {}
        # memos: see `once`
        self.final: dict[Any, tuple[Value | None, int]] = {}  # + how deep computing it went
        self.partial: dict[Any, Value | None] = {}  # cut answers, for the outermost query only
        self.rooted: dict[Any, Value | None] = {}  # cut answers of outermost queries
        self.seeds: dict[Any, Value | None] = {}  # what a self-reference reads meanwhile
        self.active: dict[Any, None] = {}  # the queries being computed, outermost first
        self.cuts = 0
        self.high = 0
        self.method_names: set[str] = set()
        self.properties: set[str] = set()
        self.members_of: dict[tuple[str, str], list[int]] = {}
        self.function_names: set[str] = set()
        self.cached: set[str] = set()  # decorated free functions: `get_x.cache_clear()`
        for i, f in enumerate(self.functions):
            if f.language != "python":
                continue
            self.function_names.add(f.function_name)
            if f.decorators and not f.class_name:
                self.cached.add(f.function_name)
            if f.class_name:
                self.method_names.add(f.function_name)
                self.members_of.setdefault((f.file_path, f.class_name), []).append(i)
                if self.is_property(i):
                    self.properties.add(f.function_name)
        # class attributes that hold an object whose class is a descriptor
        kinds = {
            f.class_name
            for f in self.functions
            if f.function_name in ("__get__", "__set__", "__delete__") and f.class_name
        }
        kinds |= {
            cls
            for (_, lang, cls), bases in dict.items(resolver.bases_file)
            if lang == "python" and not kinds.isdisjoint(b.split("[")[0] for b in bases)
        }
        self.described = {
            key.rpartition(".")[2]
            for held in dict.values(resolver.module_vars)
            for key, made in held.items()
            if "." in key and made.endswith("()") and made[:-2].rpartition(".")[2] in kinds
        }
        if resolver.tracking:
            r, names = resolver, Keys("?N ")
            self.described = TrackedSet(self.described, r, names)
            self.method_names = TrackedSet(self.method_names, r, names)
            self.function_names = TrackedSet(self.function_names, r, names)
            self.properties = TrackedSet(self.properties, r, names)
            self.cached = TrackedSet(self.cached, r, names)
            self.members_of = Tracked(self.members_of, r, names)

        self.maybe = MaybeTypes(self)

    def agreement(self, values: set[Value | None]) -> Value | None:
        """What all bindings of a name, or all returns of a function, agree on."""
        return agreement(values)

    def is_property(self, j: int) -> bool:
        return any(d.lstrip("@") in _PROPERTY for d in self.functions[j].decorators)

    # ── dependencies ────────────────────────────────────
    def touch(self, i: int) -> None:
        """Note that the current node depends on the body of function `i`."""
        self.r.seen.add(self.functions[i].id)

    # ── memo ────────────────────────────────────────────
    def once(self, frame: Any, key: Any, compute: Callable[[], Value | None]) -> Value | None:
        """`compute()`, run as `frame` and kept as `key`. A cycle or depth cut makes an answer
        depend on where the walk started, so such an answer is never reused inside another
        outermost query: only within the one that computed it, or as that query's own."""
        depth = len(self.active)
        if (hit := self.final.get(key)) and depth + hit[1] <= _MAX_DEPTH * 4:
            self.high = max(self.high, depth + hit[1])
            return hit[0]
        if not depth and key in self.rooted:
            return self.rooted[key]
        if key in self.partial:
            self.cuts += 1
            return self.partial[key]
        if frame in self.active:
            # reading itself directly is the same from anywhere; any longer cycle is not
            if next(reversed(self.active)) != frame:
                self.cuts += 1
            return self.seeds.get(frame)
        if depth > _MAX_DEPTH * 4:
            self.cuts += 1
            return None
        cuts, high = self.cuts, self.high
        self.active[frame] = None
        self.high = depth + 1
        try:
            value = compute()
        finally:
            del self.active[frame]
            self.seeds.pop(frame, None)
            height = self.high - depth
            self.high = max(high, self.high)
        if self.cuts == cuts:
            self.final[key] = (value, height)
        else:
            self.partial[key] = value
        if not depth:
            if self.cuts != cuts:
                self.rooted[key] = value
            self.partial.clear()
        return value

    # ── parsing ─────────────────────────────────────────
    def tree(self, i: int) -> _Def | None:
        self.touch(i)
        if i not in self.trees:
            node: Any = None
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", SyntaxWarning)
                    body = ast.parse(self.functions[i].source_text).body
                if body and isinstance(body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
                    node = body[0]
            except (SyntaxError, ValueError, RecursionError):
                pass  # unparsable: this function just contributes no types
            self.trees[i] = node
        return self.trees[i]

    def nodes(self, i: int) -> list[ast.AST]:
        self.touch(i)
        if i not in self.walked:
            node = self.tree(i)
            self.walked[i] = [] if node is None else _walk(node)
        return self.walked[i]

    def frame(self, i: int) -> Frame | None:
        self.touch(i)
        if i not in self.frames:
            node = self.tree(i)
            up = self.r.parent.get(i)
            outer = self.frame(up) if up is not None else None
            self.frames[i] = (
                None if node is None else Frame(i, node, _bindings(node, self.nodes(i)), outer)
            )
        return self.frames[i]

    # ── names ───────────────────────────────────────────
    def module(self, path: str, name: str) -> list[str]:
        if self.r.tracking:  # before the memo, which would hide the lookup
            for part in name.split("."):
                self.r.note(f"?M {part}")
        if (path, name) not in self.modules:
            self.modules[(path, name)] = sorted(self.r.modules.files(name, "python", path))
        return self.modules[(path, name)]

    def lookup(self, path: str, name: str) -> Value | None:
        """What the module-level `name` of file `path` is."""
        previous = self.r.reading(f"n{path}\0{name}")
        key = ("module", path, name)
        found = self.once(key, key, lambda: self.find(path, name))
        self.r.seen = previous
        return found

    def find(self, path: str, name: str) -> Value | None:
        if (path, name) in self.r.classes:
            return Value("class", path, name)
        top = [
            j
            for j in self.r.by_file_name.get((path, name), [])
            if j not in self.r.parent and not self.functions[j].class_name
        ]
        if top:
            return self.decorated_top(path, top[-1]) or Value("func", path, top[-1])
        if typed := self.r.module_vars.get(path, {}).get(name):
            return self.variable(path, name, typed)
        imports = self.r.imports.get(path, {})
        if (target := imports.get(name)) is not None:
            return self.imported(path, target)
        for key, mod in imports.items():
            if key[:1] == "*":
                for where in self.module(path, mod):
                    if found := self.lookup(where, name):
                        return found
        return None

    def variable(self, path: str, name: str, typed: str) -> Value | None:
        """A module variable typed by `f()` (a class or an annotated function) or by `T`."""
        if typed.startswith("="):  # a type alias names classes
            return as_classes(self.annotation(path, ast.Constant(typed[1:]), None))
        if not typed.endswith("()"):
            return self.annotation(path, ast.Constant(typed), None)
        head, *rest = typed[:-2].split(".")
        made = self.lookup(path, head) if head != name else None
        for part in rest:
            made = self.attribute(made, part)
        if made and made.kind == "class":
            return Value("inst", made.where, made.name)
        return self.result(made.name, None) if made and made.kind == "func" else None

    def reexported(self, path: str, module: str, name: str) -> Value | None:
        """`pkg.name` when `pkg/__init__.py` only re-exports: it has no function, so its imports
        are not recorded. The package's one class or function of that name."""
        packages = [
            f.rsplit("/", 1)[0] + "/"
            for f in self.module(path, module)
            if f.endswith("/__init__.py")
        ]
        inside = tuple(packages)
        if not inside:
            return None
        classes = [p for p in self.r.class_files.get(("python", name), ()) if p.startswith(inside)]
        funcs = [
            j
            for j in self.r.by_name.get(("python", name), [])
            if j not in self.r.parent
            and not self.functions[j].class_name
            and self.functions[j].file_path.startswith(inside)
        ]
        if len(classes) + len(funcs) != 1:
            return None
        if classes:
            return Value("class", classes[0], name)
        return Value("func", self.functions[funcs[0]].file_path, funcs[0])

    def imported(self, path: str, target: str) -> Value | None:
        """What an import of the dotted `target`, written in `path`, binds."""
        mod, name = split_target(target)
        if mod:
            files = self.r.closest(path, set(self.module(path, mod)))[0]
            for where in files:
                if found := self.lookup(where, name):
                    return found
        if self.module(path, target):
            return Value("module", path, target)
        if mod and name[:1].isupper():  # re-exported by a module without functions of its own
            found = self.r.class_files.get(("python", name), set()) & set(self.module(path, mod))
            if len(found) == 1:
                return Value("class", next(iter(found)), name)
        return None

    def name(self, frame: Frame, name: str) -> Value | None:
        """Value of `name` as seen from `frame`; None unless every binding agrees."""
        f = self.functions[frame.fn]
        at: Frame | None = frame
        while at is not None and name not in at.bindings:
            at = at.outer
        if f.class_name and name in ("self", "cls") and self.is_receiver(at, name):
            return Value("inst" if name == "self" else "class", f.file_path, f.class_name)
        if at is None:
            return self.lookup(f.file_path, name)
        previous = self.r.reading(f"v{self.functions[at.fn].id}\0{name}")
        found = self.bound(at, name)
        self.r.seen = previous
        return found

    def bound(self, at: Frame, name: str) -> Value | None:
        """What the bindings of `name` in frame `at` agree on."""
        self.touch(at.fn)
        key = ("name", at.fn, name)
        return self.once(key, key, lambda: self.merged(at, name, key))

    def merged(self, at: Frame, name: str, key: Any) -> Value | None:
        plain: list[tuple[str, Any]] = []
        again: list[tuple[str, Any]] = []  # `url = url.copy_with()`: typed by the others
        several = len(at.bindings[name]) > 1
        for how, what in at.bindings[name]:
            if how == "expr" and isinstance(what, ast.Constant) and what.value is None:
                continue
            reads = (
                several
                and how == "expr"
                and any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(what))
            )
            (again if reads else plain).append((how, what))
        kinds = {self.binding(at, name, how, what) for how, what in plain}
        value = self.agreement(kinds)
        if value and again:
            self.seeds[key] = value  # what the self-referring bindings read
            more = {p for how, what in again for p in parts(self.binding(at, name, how, what))}
            value = join([value, *more])
        return value

    def is_receiver(self, frame: Frame | None, name: str) -> bool:
        """`name` is the method's own first parameter, not a local or another argument."""
        if frame is None:
            return True
        args = [*frame.node.args.posonlyargs, *frame.node.args.args]
        hows = {how for how, _ in frame.bindings[name]}
        return bool(args) and args[0].arg == name and hows <= {"param", "ann"}

    def binding(self, frame: Frame, name: str, how: str, what: Any) -> Value | None:
        path = self.functions[frame.fn].file_path
        if how == "expr":
            if isinstance(what, ast.Yield):
                return self.sent(frame.fn)
            return self.expr(frame, what)
        if how == "ann":
            return self.annotation(path, what, None)
        if how in ("item", "held"):
            return item(self.expr(frame, what), "items" if how == "item" else "map")
        if how == "enter":
            return self.enter(self.expr(frame, what))
        if how == "def":
            return self.decorated(frame, what.decorator_list)
        if how == "import":
            return self.imported(path, what)
        if how == "class":  # its own methods, or a name no module-level class also has
            members = self.members_of.get((path, name), [])
            own = any(self.r.parent.get(j) == frame.fn for j in members)
            shared = any(self.r.parent.get(j) is None for j in members)
            if (path, name) not in self.r.classes or (shared and not own):
                return None
            return Value("class", path, name)
        if how == "param":
            return self.fixture(frame.fn, name)
        return None

    def sent(self, i: int) -> Value | None:
        """What `x = yield` receives: the send type of a `-> Generator[Y, S, R]`."""
        node = self.tree(i)
        returns = node.returns if node is not None else None
        if (
            isinstance(returns, ast.Subscript)
            and _dotted(returns.value).rsplit(".", 1)[-1] in ("Generator", "AsyncGenerator")
            and isinstance(returns.slice, ast.Tuple)
            and len(returns.slice.elts) > 1
        ):
            return self.annotation(self.functions[i].file_path, returns.slice.elts[1], None)
        return None

    def fixture(self, i: int, name: str) -> Value | None:
        """What the pytest fixture parameter `name` of function `i` is given."""
        j = self.fixture_function(i, name)
        return None if j is None else self.result(j, None, unwrap=True)

    def fixture_function(self, i: int, name: str) -> int | None:
        """The fixture behind parameter `name`: same file, else the nearest conftest.py above."""
        path = self.functions[i].file_path
        directory = path.replace("\\", "/").rsplit("/", 1)[0]
        cands = []
        for j in self.r.by_name.get(("python", name), []):
            g = self.functions[j]
            if j == i or not any("fixture" in d for d in g.decorators):
                continue
            where, _, file = g.file_path.replace("\\", "/").rpartition("/")
            if g.file_path == path:
                cands.append((len(directory) + 1, j))
            elif file == "conftest.py" and f"{directory}/".startswith(f"{where}/"):
                cands.append((len(where), j))
        return max(cands)[1] if cands else None

    # ── expressions ─────────────────────────────────────
    def expr(self, frame: Frame, node: ast.AST) -> Value | None:
        if isinstance(node, ast.Name):
            return self.name(frame, node.id)
        if isinstance(node, ast.Attribute):
            return self.submodule(frame, node) or self.attribute(
                self.expr(frame, node.value), node.attr
            )
        if isinstance(node, ast.Call):
            return self.call(frame, node)
        if isinstance(node, (ast.Await, ast.NamedExpr)):
            return self.expr(frame, node.value)
        if isinstance(node, (ast.IfExp, ast.BoolOp)):
            operands = [node.body, node.orelse] if isinstance(node, ast.IfExp) else node.values
            return join({self.expr(frame, p) for p in operands})
        if isinstance(node, ast.Subscript):
            base = self.expr(frame, node.value)
            if isinstance(node.slice, ast.Slice):
                return join(p for p in parts(base) if p.kind == "items")
            return join([item(base), item(base, "map")])
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return holder("items", self.expr(frame, node.elt))
        if isinstance(node, (ast.List, ast.Set, ast.Tuple)) and node.elts:
            held = {
                (
                    item(self.expr(frame, e.value))
                    if isinstance(e, ast.Starred)
                    else self.expr(frame, e)
                )
                for e in node.elts
            }
            return holder("items", self.agreement(held))
        if isinstance(node, ast.DictComp):
            return holder("map", self.expr(frame, node.value))
        if isinstance(node, ast.Dict) and node.values:
            return holder("map", self.agreement({self.expr(frame, v) for v in node.values}))
        return None

    def held(self, frame: Frame, node: ast.Call) -> Value | None:
        """What a call on a container gives: `d.get(k)`, `d.values()`, `xs.pop()`, `sorted(xs)`."""
        func = node.func
        if isinstance(func, ast.Name):
            if func.id in _SAME_ITEMS and node.args and func.id not in frame.bindings:
                return holder("items", item(self.expr(frame, node.args[0])))
        elif isinstance(func, ast.Attribute) and func.attr in _HOLDER_METHODS:
            base = self.expr(frame, func.value)
            if func.attr == "copy":
                return join(p for p in parts(base) if p.kind in ("items", "map"))
            if func.attr == "values":
                return holder("items", item(base, "map"))
            return join([item(base), item(base, "map")])
        return None

    def submodule(self, frame: Frame, node: ast.Attribute) -> Value | None:
        """`pkg.sub` under `import pkg.sub`, where `pkg/__init__.py` has nothing to index."""
        head, _, rest = _dotted(node).partition(".")
        path = self.functions[frame.fn].file_path
        target = self.r.imports.get(path, {}).get(head)
        if target is None or head in frame.bindings or not self.module(path, f"{target}.{rest}"):
            return None
        return Value("module", path, f"{target}.{rest}")

    def call(self, frame: Frame, node: ast.Call) -> Value | None:
        func = node.func
        path = self.functions[frame.fn].file_path
        if isinstance(func, ast.Name) and func.id == "super" and "super" not in frame.bindings:
            cls = self.functions[frame.fn].class_name
            return Value("super", path, cls) if cls else None
        if _dotted(func).rsplit(".", 1)[-1] == "cast" and len(node.args) == 2:
            return self.annotation(path, node.args[0], None)
        if found := self.held(frame, node):
            return found
        value = self.expr(frame, func)
        return join({self.called(frame, func, made) for made in parts(value)})

    def called(self, frame: Frame, func: ast.expr, made: Value) -> Value | None:
        """What calling `made`, written as `func`, gives."""
        if made.kind == "class":
            built = _dotted(func).rsplit(".", 1)[-1] == made.name
            return Value("inst", made.where, made.name, built)
        if made.kind == "func":
            owner = self.expr(frame, func.value) if isinstance(func, ast.Attribute) else None
            return self.result(made.name, owner)
        if made.kind == "inst" and (found := self.member(made, "__call__")):
            return self.result(found[0], made)
        return None

    def member(self, value: Value, name: str) -> list[int]:
        """Methods `name` of the class of `value`, up its MRO."""
        if value.kind != "super" and (
            own := self.r.members("python", value.name, name, [value.where])
        ):
            return list(own)
        found, conf = self.r.inherited("python", name, value.where, value.name)
        return [] if conf == "guess" else list(found)  # a guessed base proves nothing

    def attribute(self, base: Value | None, name: str) -> Value | None:
        if base is None or base.kind in ("func", "items", "map"):
            return None
        if base.kind == "union":
            return join({self.attribute(p, name) for p in base.name})
        if base.kind == "module":
            for where in self.r.closest(base.where, set(self.module(base.where, base.name)))[0]:
                if found := self.lookup(where, name):
                    return found
            sub = f"{base.name}.{name}"
            if self.module(base.where, sub):
                return Value("module", base.where, sub)
            return self.reexported(base.where, base.name, name)
        if methods := self.member(base, name):
            j = methods[-1]
            if self.is_property(j):
                return self.result(j, base) if base.kind != "class" else None
            return Value("func", self.functions[j].file_path, j)
        if base.kind == "super":
            return None
        ancestors = self.r.mro("python", base.where, base.name)
        for where, cls in [(base.where, base.name), *((w, c) for w, c, _ in ancestors)]:
            declared = self.r.module_vars.get(where, {}).get(f"{cls}.{name}")
            if declared and (found := self.variable(where, name, declared)):
                if not declared.endswith("()"):
                    return found
                if getter := self.descriptor(base, name, "__get__"):
                    return self.result(getter[1][0], getter[0])
                if own := self.attributes(where, cls).get(name):  # the class only gives a default
                    return self.agreement({found, self.agreed(own, f"s{where}\0{cls}\0{name}")})
                return found
            if sites := self.attributes(where, cls).get(name):
                return self.agreed(sites, f"s{where}\0{cls}\0{name}")
        return None

    def attributes(self, path: str, cls: str) -> dict[str, list[tuple[int, str, Any]]]:
        previous = self.r.reading(f"a{path}\0{cls}")
        found = self.collect_attributes(path, cls)
        self.r.seen = previous
        return found

    def collect_attributes(self, path: str, cls: str) -> dict[str, list[tuple[int, str, Any]]]:
        """`self.x = ...` / `self.x: T` of the class's methods: x -> (method, how, node)."""
        if (path, cls) not in self.attrs:
            out: dict[str, list[tuple[int, str, Any]]] = {}
            for j in self.members_of.get((path, cls), []):
                self.touch(j)
                if not _SELF_SET_RE.search(self.functions[j].source_text):
                    continue
                for n in self.nodes(j):
                    if isinstance(n, ast.Assign):
                        pairs = [(t, "expr", n.value) for t in n.targets]
                    elif isinstance(n, ast.AnnAssign):
                        pairs = [(n.target, "ann", n.annotation)]
                    else:
                        continue
                    for target, how, what in pairs:
                        if isinstance(target, ast.Attribute) and _dotted(target.value) == "self":
                            out.setdefault(target.attr, []).append((j, how, what))
            self.attrs[(path, cls)] = out
        return self.attrs[(path, cls)]

    def agreed(self, sites: list[tuple[int, str, Any]], node: str) -> Value | None:
        previous = self.r.reading(node)
        found = self.agree(sites)
        self.r.seen = previous
        return found

    def agree(self, sites: list[tuple[int, str, Any]]) -> Value | None:
        key = ("attr", id(sites))
        return self.once(key, key, lambda: self.merge_sites(sites))

    def merge_sites(self, sites: list[tuple[int, str, Any]]) -> Value | None:
        found: set[Value | None] = set()
        declared = [s for s in sites if s[1] == "ann"]
        for j, how, what in declared or sites:
            if how == "expr" and isinstance(what, ast.Constant) and what.value is None:
                continue
            frame = self.frame(j)
            if frame is not None:
                found.add(self.binding(frame, "", how, what))
        return self.agreement(found)

    # ── types of functions ──────────────────────────────
    def annotation(self, path: str, node: Any, owner: Value | None) -> Value | None:
        """The instance an annotation written in `path` describes."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except (SyntaxError, ValueError):
                return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self.union(path, [node.left, node.right], owner)
        if isinstance(node, ast.Subscript):
            head = _dotted(node.value).rsplit(".", 1)[-1]
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            if head in ("Optional", "Annotated", "ClassVar", "Final"):
                return self.annotation(path, args[0], owner)
            if head == "Union":
                return self.union(path, args, owner)
            if head in ("type", "Type"):
                return as_classes(self.annotation(path, args[0], owner))
            if head in _SEQUENCES or head in _MAPPINGS:
                own = self.lookup(path, head) if isinstance(node.value, ast.Name) else None
                if own is None:  # not a class of the project with the name of a container
                    return self.contained(path, head, args, owner)
            node = node.value  # a generic class of ours: `Box[int]` is a Box
        dotted = _dotted(node)
        if not dotted:
            return None
        if dotted.rsplit(".", 1)[-1] == "Self":
            return Value("inst", owner.where, owner.name) if owner else None
        head, *rest = dotted.split(".")
        found = self.lookup(path, head)
        for part in rest:
            found = self.attribute(found, part) if found and found.kind == "module" else None
        if found and all(p.kind == "class" for p in parts(found)):
            return join(Value("inst", p.where, p.name) for p in parts(found))
        return None

    def contained(self, path: str, head: str, args: list[Any], owner: Value | None) -> Value | None:
        """`list[T]`, `tuple[T, ...]`, `dict[K, V]`: what it holds."""
        if head in _MAPPINGS:
            return holder("map", self.annotation(path, args[1], owner)) if len(args) == 2 else None
        if head in ("tuple", "Tuple"):
            args = [a for a in args if not (isinstance(a, ast.Constant) and a.value is ...)]
            return holder("items", self.union(path, args, owner))
        return holder("items", self.annotation(path, args[0], owner))

    def union(self, path: str, members: list[Any], owner: Value | None) -> Value | None:
        return self.agreement(
            {
                self.annotation(path, p, owner)
                for p in members
                if not (isinstance(p, ast.Constant) and p.value is None)
            }
        )

    def result(self, j: int, owner: Value | None, unwrap: bool = False) -> Value | None:
        previous = self.r.reading(self.functions[j].id)
        found = self.returned(j, owner, unwrap)
        self.r.seen = previous
        return found

    def returned(self, j: int, owner: Value | None, unwrap: bool) -> Value | None:
        """What calling function `j` returns: its annotation, else what every `return` agrees
        on. `unwrap` takes the item of a generator (fixtures, context managers)."""
        return self.once(
            ("result", j), (j, owner, unwrap), lambda: self.infer_result(j, owner, unwrap)
        )

    def infer_result(self, j: int, owner: Value | None, unwrap: bool) -> Value | None:
        node = self.tree(j)
        if node is None:
            return None
        f = self.functions[j]
        if f.class_name and (owner is None or owner.kind not in ("inst", "class")):
            owner = Value("inst", f.file_path, f.class_name)
        returns: Any = node.returns
        declared: Value | None = None
        if returns is not None:
            if (
                unwrap
                and isinstance(returns, ast.Subscript)
                and _dotted(returns.value).rsplit(".", 1)[-1] in _GENERATORS
            ):
                sl = returns.slice
                returns = sl.elts[0] if isinstance(sl, ast.Tuple) else sl
            declared = self.annotation(f.file_path, returns, owner)
            # a class with no methods only declares a shape: the returns say what it is
            if declared and (
                declared.kind != "inst" or (declared.where, declared.name) in self.members_of
            ):
                return declared
        own = self.nodes(j)
        yields = [n for n in own if isinstance(n, ast.Yield)]
        if yields and not unwrap:
            return declared  # a generator object
        exits: Sequence[ast.Return | ast.Yield] = yields or [
            n for n in own if isinstance(n, ast.Return)
        ]
        frame = self.frame(j)
        if frame is None:
            return declared
        values: set[Value | None] = set()
        for out in exits:
            value = out.value
            if value is None or (isinstance(value, ast.Constant) and value.value is None):
                continue
            values.add(self.expr(frame, value))
        return join([declared, self.agreement(values)])

    def enter(self, manager: Value | None) -> Value | None:
        """What `with manager as x` binds."""
        if manager is not None and manager.kind == "union":
            return join({self.enter(m) for m in manager.name})
        if manager is not None and manager.kind == "items":
            return item(manager)  # `@contextmanager def f() -> Iterator[T]`
        if manager is None or manager.kind != "inst":
            return manager  # a `@contextmanager` call already gave the yielded item
        if found := self.member(manager, "__enter__") or self.member(manager, "__aenter__"):
            return self.result(found[0], manager)
        return manager

    def decorator_type(self, frame: Frame | None, path: str, deco: ast.expr) -> Value | None:
        """The object a decorator replaces its function with, read off the decorator's return
        annotation (`-> Group`, `-> Callable[..., Group]`, or a union of the two). None for
        anything else: the name then stays the function (pass-through, `functools.wraps`)."""
        factory = isinstance(deco, ast.Call)
        func = deco.func if isinstance(deco, ast.Call) else deco
        if frame is not None:
            made = self.expr(frame, func)
        else:
            head, *rest = (_dotted(func) or "?").split(".")
            made = self.lookup(path, head)
            for part in rest:
                made = self.attribute(made, part)
        if made is None or made.kind != "func":
            return None
        previous = self.r.reading(self.functions[made.name].id)
        found = self.declared(made.name, factory)
        self.r.seen = previous
        return found

    def declared(self, j: int, factory: bool) -> Value | None:
        """The class the return annotation of decorator `j` names."""
        if (node := self.tree(j)) is None:
            return None
        g = self.functions[j]
        owner = Value("inst", g.file_path, g.class_name) if g.class_name else None
        parts: list[Any] = [(node.returns, factory)]
        found: set[Value] = set()
        while parts:
            ann, wrapped = parts.pop()
            if isinstance(ann, ast.BinOp):
                parts += [(ann.left, wrapped), (ann.right, wrapped)]
            elif isinstance(ann, ast.Subscript) and _dotted(ann.value).endswith("Callable"):
                if wrapped and isinstance(ann.slice, ast.Tuple) and len(ann.slice.elts) == 2:
                    parts.append((ann.slice.elts[1], False))
            elif (
                ann is not None
                and not wrapped
                and (value := self.annotation(g.file_path, ann, owner))
            ):
                found.add(value)
        return found.pop() if len(found) == 1 else None

    def decorated_top(self, path: str, j: int) -> Value | None:
        """Type of a module-level function's name under its decorators."""
        for written in self.functions[j].decorators:
            try:
                deco = ast.parse(written.lstrip("@"), mode="eval").body
            except (SyntaxError, ValueError):
                continue
            if found := self.decorator_type(None, path, deco):
                return found
        return None

    def decorated(self, frame: Frame, decorators: list[ast.expr]) -> Value | None:
        """Type of a nested `def` name under its decorators."""
        path = self.functions[frame.fn].file_path
        for deco in decorators:  # the outermost decides
            if found := self.decorator_type(frame, path, deco):
                return found
        return None

    # ── edges ───────────────────────────────────────────
    def wanted(self, i: int) -> bool:
        """Cheap test: can typing this body add anything the name-based pass did not?"""
        f = self.functions[i]
        source = f.source_text
        if self.r.tracking:  # set operations below do not go through `__contains__`
            for name in (*_ATTR_RE.findall(source), *_OWNER_RE.findall(source)):
                self.r.note(f"?N {name}")
            for name, _ in f.call_refs:
                self.r.note(f"?N {name}")
            self.r.note("?N __enter__")
            self.r.note("?N __get__")
            self.r.note("?N __call__")
        if _DECORATED_RE.search(source):  # a nested definition with a decorator
            return True
        done = {
            self.functions[t].function_name
            for t, (kind, _, conf) in self.r.out.get(i, {}).items()
            if conf != "guess" and kind == "CALLS"
        }
        if self.method_names & _CONTEXT and "with " in source:
            return True
        written = set(_ATTR_RE.findall(source))
        called = set()
        objects = "__call__" in self.method_names
        for name, recv in f.call_refs:
            called.add(name)
            if not recv and name == "cls" and f.class_name:
                return True
            if name in done:
                continue
            if name in self.properties:  # `self.kind()` runs the getter and calls its value
                return True
            if recv not in ("self", "cls") and name in self.function_names:
                return True
            # `self.convert()` may hold an object with a `__call__`
            if objects and name not in self.function_names and name not in _BUILTINS:
                return True
        if not self.described.isdisjoint(written):
            return True
        if any(n in self.method_names and seen.search(source) for n, seen in _IMPLICIT.items()):
            return True
        # methods and properties read but not called
        return not (written - called - done).isdisjoint(self.method_names) or (
            not self.cached.isdisjoint(_OWNER_RE.findall(source))
        )

    def run(self, i: int) -> None:
        """Link what the types of function `i`'s receivers prove."""
        if not self.wanted(i) or (frame := self.frame(i)) is None:
            return
        called: set[int] = set()
        nodes = self.nodes(i)
        implicit = {name for name in _IMPLICIT if name in self.method_names}
        for node in nodes:
            if isinstance(node, ast.Call):
                called.add(id(node.func))
                self.link_call(i, frame, node.func)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                self.link_context(i, frame, node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for deco in node.decorator_list:
                    if not isinstance(deco, ast.Call):
                        self.link_reference(i, frame, deco)
        for node in nodes if implicit else ():
            for operand, name, of_items, sure in self.implicit(node, frame):
                if name not in implicit and _FALLBACK.get(name) not in implicit:
                    continue
                value = self.expr(frame, operand)
                for v in parts(item(value) if of_items else value):
                    if v.kind == "inst":
                        self.r.typed_link(i, self.special(v, name), "CALLS", flow=not sure)
        for node in nodes:
            if isinstance(node, ast.Attribute):
                if isinstance(node.ctx, ast.Load):
                    self.link_attribute(i, frame, node, id(node) in called)
                elif node.attr in self.properties:
                    self.link_setter(i, frame, node)
                elif node.attr in self.described:
                    way = "__set__" if isinstance(node.ctx, ast.Store) else "__delete__"
                    self.link_descriptor(i, frame, node, way)

    def special(self, value: Value, name: str) -> list[int]:
        """The method of `value`'s class that an implicit call of `name` runs."""
        found = self.member(value, name)
        if not found and name in _FALLBACK:
            found = self.member(value, _FALLBACK[name])
        return found[:1]

    def implicit(self, node: ast.AST, frame: Frame) -> list[tuple[ast.expr, str, bool, bool]]:
        """(object, method, of its items, sure) of every method the syntax of `node` runs
        without naming it."""
        out: list[tuple[ast.expr, str, bool, bool]] = []

        def runs(operand: ast.expr, name: str, of_items: bool = False, sure: bool = True) -> None:
            if not isinstance(operand, ast.Constant):
                out.append((operand, name, of_items, sure))

        def truth(test: ast.expr) -> None:
            while isinstance(test, ast.BoolOp):  # its other values are seen at the `and` itself
                test = test.values[-1]
            if not isinstance(test, ast.Compare):
                runs(test, "__bool__")

        if isinstance(node, (ast.For, ast.comprehension)):
            runs(node.iter, "__aiter__" if getattr(node, "is_async", 0) else "__iter__")
            for test in getattr(node, "ifs", ()):
                truth(test)
        elif isinstance(node, ast.AsyncFor):
            runs(node.iter, "__aiter__")
        elif isinstance(node, ast.YieldFrom):
            runs(node.value, "__iter__")
        elif isinstance(node, (ast.If, ast.IfExp, ast.While, ast.Assert)):
            truth(node.test)
        elif isinstance(node, ast.BoolOp):
            for value in node.values[:-1]:
                truth(value)
        elif isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not):
                truth(node.operand)
        elif isinstance(node, ast.Subscript):
            runs(node.value, _SUBSCRIPTS[type(node.ctx)])
            if not isinstance(node.slice, ast.Slice):
                runs(node.slice, "__hash__", sure=False)
        elif isinstance(node, ast.FormattedValue):
            runs(node.value, "__repr__" if node.conversion == ord("r") else "__str__")
        elif isinstance(node, ast.BinOp):
            name = _OPERATORS[type(node.op)]
            runs(node.left, name)
            runs(node.right, f"__r{name[2:]}", sure=False)
            if isinstance(node.op, ast.Mod) and isinstance(
                node.left, (ast.Constant, ast.JoinedStr)
            ):
                shown = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
                for value in shown:
                    runs(value, "__str__", sure=False)
        elif isinstance(node, ast.AugAssign):
            runs(node.target, f"__i{_OPERATORS[type(node.op)][2:]}")
        elif isinstance(node, ast.Compare):
            for left, op, right in zip(
                [node.left, *node.comparators], node.ops, node.comparators, strict=False
            ):
                if isinstance(op, (ast.In, ast.NotIn)):
                    runs(right, "__contains__")
                    runs(left, "__hash__", sure=False)
                elif name := _OPERATORS.get(type(op), ""):
                    runs(left, name)
        elif isinstance(node, ast.Call):
            self.implicit_call(node, frame, runs)
        return out

    def implicit_call(self, node: ast.Call, frame: Frame, runs: Callable[..., None]) -> None:
        """What a builtin, `copy` or a container's method runs on what it is given."""
        func = node.func
        if isinstance(func, ast.Name) and func.id in frame.bindings:
            return
        if isinstance(func, ast.Name):
            if name := _BUILTIN_CALLS.get(func.id, ""):
                for a in node.args:
                    runs(a, name)
            if func.id in _HASHING and node.args:
                runs(node.args[0], _HASHING[func.id], of_items=True, sure=False)
        elif isinstance(func, ast.Attribute):
            if func.attr in _KEYED and node.args:
                runs(node.args[0], _KEYED[func.attr], sure=False)
            elif func.attr == "format" and isinstance(func.value, ast.Constant):
                for a in (*node.args, *(k.value for k in node.keywords)):
                    runs(a, "__str__", sure=False)
        written = _dotted(func)
        if "copy" in written and node.args:
            head, dot, rest = written.partition(".")
            path = self.functions[frame.fn].file_path
            target = self.r.imports.get(path, {}).get(head, head)
            if name := _COPIES.get(f"{target}{dot}{rest}", ""):
                runs(node.args[0], name)

    def descriptor(self, base: Value, name: str, method: str) -> tuple[Value, list[int]] | None:
        """The object a class attribute `name` of `base` is, when its class has `method`."""
        if name not in self.described or base.kind != "inst":
            return None
        ancestors = self.r.mro("python", base.where, base.name)
        for where, cls in [(base.where, base.name), *((w, c) for w, c, _ in ancestors)]:
            made = self.r.module_vars.get(where, {}).get(f"{cls}.{name}", "")
            if made.endswith("()") and (found := self.variable(where, name, made)):
                methods = self.member(found, method) if found.kind == "inst" else []
                return (found, methods[:1]) if methods else None
        return None

    def link_descriptor(self, i: int, frame: Frame, node: ast.Attribute, method: str) -> bool:
        """`x.name` of a class with `name = Thing()` in its body runs `Thing.__get__`."""
        linked = False
        for base in parts(self.expr(frame, node.value)):
            if found := self.descriptor(base, node.attr, method):
                self.r.typed_link(i, found[1], "CALLS")
                linked = True
        return linked

    def link_setter(self, i: int, frame: Frame, node: ast.Attribute) -> None:
        """`x.name = v` and `del x.name` run the property's setter and deleter."""
        ending = ".setter" if isinstance(node.ctx, ast.Store) else ".deleter"
        base = self.expr(frame, node.value)
        for b in parts(base):
            if b.kind == "inst":
                found = [
                    j
                    for j in self.member(b, node.attr)
                    if any(d.endswith(ending) for d in self.functions[j].decorators)
                ]
                self.r.typed_link(i, found, "CALLS", virtual=not b.built, flow=b is not base)

    def possible(self, frame: Frame, node: ast.expr) -> list[Value]:
        """The classes some binding of an untyped receiver gives it: a may, never a must."""
        value = self.maybe.expr(frame, node)
        return [v for v in parts(value) if v.kind in ("inst", "class")]

    def link_attribute(self, i: int, frame: Frame, node: ast.Attribute, called: bool) -> None:
        """A property read, a method or function handed around, `func.attribute`."""
        if node.attr in self.described and self.link_descriptor(i, frame, node, "__get__"):
            return
        base: Value | None = None
        if node.attr in self.method_names and not called:
            base = self.expr(frame, node.value)
            typed = [b for b in parts(base) if b.kind in ("inst", "class", "super")]
            for b in typed:
                found = self.member(b, node.attr)[:1]
                runs = bool(found) and self.is_property(found[0])
                if found and not (runs and b.kind == "class"):
                    kind = "CALLS" if runs else "REF"  # reading a property runs it
                    self.r.typed_link(
                        i, found, kind, virtual=not b.built, flow=runs and base is not b
                    )
            if typed:
                return
        if isinstance(node.value, ast.Name) and node.value.id in self.cached:
            owner = self.expr(frame, node.value)
            if owner and owner.kind == "func":
                self.r.typed_link(i, [owner.name], "REF")
                return
        if not called and node.attr in self.function_names:
            base = base or self.expr(frame, node.value)
            if base and base.kind == "module":
                self.link_reference(i, frame, node)

    def link_context(self, i: int, frame: Frame, node: ast.With | ast.AsyncWith) -> None:
        """`with x:` calls x's `__enter__` and `__exit__`."""
        prefix = "__a" if isinstance(node, ast.AsyncWith) else "__"
        for item in node.items:
            for value in parts(self.expr(frame, item.context_expr)):
                if value.kind == "inst":
                    for name in (f"{prefix}enter__", f"{prefix}exit__"):
                        self.r.typed_link(i, self.member(value, name), "CALLS")

    def link_call(self, i: int, frame: Frame, func: ast.expr) -> None:
        if isinstance(func, ast.Attribute):
            if func.attr not in self.method_names:
                value = self.attribute(self.expr(frame, func.value), func.attr)
            else:
                base = self.expr(frame, func.value)
                typed = [b for b in parts(base) if b.kind in ("inst", "class", "super")]
                for b in typed:
                    found = self.member(b, func.attr)
                    if found and self.is_property(found[0]):
                        found = found[:1]  # the getter runs, not the setter of the same name
                    flow = base is not b  # one of several classes: may, not must
                    self.r.typed_link(i, found, "CALLS", virtual=not b.built, flow=flow)
                if typed:
                    return
                if base is None:
                    for b in self.possible(frame, func.value):
                        found = self.member(b, func.attr)
                        found = found[:1] if found and self.is_property(found[0]) else found
                        self.r.typed_link(i, found, "CALLS", virtual=not b.built, flow=True)
                value = self.attribute(base, func.attr)
        else:
            value = self.expr(frame, func)
        for made in parts(value):
            flow = made is not value
            if made.kind == "func":  # through a re-export or a local import
                self.r.typed_link(i, [made.name], "CALLS", flow=flow)
            elif made.kind == "class":  # running the class runs its initialiser
                self.r.typed_link(i, self.member(made, "__init__"), "CALLS", flow=flow)
            elif made.kind == "inst":
                # an instance call never runs a stub: `factory: SomeProtocol` only declares it
                found = self.member(made, "__call__")
                self.r.typed_link(i, found, "CALLS", declared=False, flow=flow)

    def link_reference(self, i: int, frame: Frame, node: ast.expr) -> None:
        value = self.expr(frame, node)
        if value and value.kind == "func":
            self.r.typed_link(i, [value.name], "REF")


class MaybeTypes(TypeFlow):
    """The same inference where one typed binding is enough: `x = cache.get(k)` followed by
    `x = Thing()` may be a Thing, and so may a parameter whose default is one."""

    def __init__(self, sure: TypeFlow) -> None:
        self.__dict__.update(sure.__dict__)  # bodies and indexes are shared, answers are not
        self.final, self.partial, self.rooted, self.seeds = {}, {}, {}, {}
        self.active = {}
        self.cuts = self.high = 0

    def agreement(self, values: set[Value | None]) -> Value | None:
        return join(values)

    def binding(self, frame: Frame, name: str, how: str, what: Any) -> Value | None:
        found = super().binding(frame, name, how, what)
        if found is None and how == "param" and frame.outer is not None:
            a = frame.node.args
            positional = [*a.posonlyargs, *a.args]
            defaults = {
                **dict(
                    zip([p.arg for p in reversed(positional)], reversed(a.defaults), strict=False)
                ),
                **{p.arg: d for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True) if d},
            }
            if name in defaults:  # evaluated where the function is defined
                return self.expr(frame.outer, defaults[name])
        return found
