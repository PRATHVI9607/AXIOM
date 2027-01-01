"""Which functions can each Python call site run: a flow-insensitive points-to analysis of
callable values (Andersen), split into per-function facts and a worklist solve over them."""

from __future__ import annotations

import ast
import builtins
import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any

from axiom.services.ast_service import is_stub
from axiom.services.flow_models import (
    CALLS,
    ELEMENTS,
    IDENTITY,
    LOADS,
    PARTIAL,
    REGISTRARS,
    STORES,
    Summary,
)
from axiom.services.module_paths import split_target
from axiom.services.py_names import built_prefix, parameters
from axiom.services.type_flow import Frame, TypeFlow, Value, _dotted, parts

logger = logging.getLogger(__name__)

# A value that may be more functions than this is one nothing can be said about.

CAP = 12
# Subclass overrides are a closed set read off the class tree, not a guess that piles up.
OVERRIDE_CAP = 48
# Methods of builtin containers, strings and loggers: they call nothing of what they are given.
LOCAL_METHODS = (
    frozenset(n for t in (list, dict, set, str, bytes) for n in dir(t))
    | {"appendleft", "popleft", "debug", "info", "warning", "error", "exception", "critical"}
)  # fmt: skip
_DEPTH = 6  # of nested expressions
# Special methods of the language. Any other `__name__` is a protocol of the project's own: a
# class defines it to have it called.
_DATA_MODEL = {
    n
    for t in (object, type, int, float, complex, str, bytes, list, dict, set, type(lambda: 0))
    for n in dir(t)
} | {
    f"__{n}__"
    for n in [
        "aenter", "aexit", "aiter", "anext", "await", "bytes", "copy", "deepcopy", "del",
        "delete", "enter", "exit", "fspath", "get", "getattr", "imatmul", "instancecheck",
        "length_hint", "matmul", "missing", "next", "post_init", "rmatmul", "set", "set_name",
        "setstate", "subclasscheck",
    ]
}  # fmt: skip
# The last parts of the names the library tables speak of: anything else is not looked up.
_BUILTINS = frozenset(dir(builtins))
_SUMMARISED = frozenset(k.rsplit(".", 1)[-1] for k in (*CALLS, *PARTIAL, *IDENTITY)) | ELEMENTS
_ANY = "\x1f"  # between the functions of one `family`
_Srcs = list[str]  # nodes, and `!skip\tid` constants: function `id` with `skip` args bound
Facts = list[list[Any]]


def const(fid: str, skip: int = 0, mark: str = "!") -> str:
    """The function value `fid` with its first `skip` parameters already bound; `mark` "@"
    says it is an object's `__call__`."""
    return f"{mark}{skip}\t{fid}"


def is_const(source: str) -> bool:
    return source[0] in "!@*"


def family(ids: Iterable[str], skip: int = 0) -> str:
    """One value that is any function of a closed set, however large: the methods that
    `getattr(self, f"visit_{kind}")` can find, the entries of a table."""
    return const(_ANY.join(ids), skip, "*")


def functions_of(value: str) -> list[str]:
    """The functions a constant stands for."""
    return value.partition("\t")[2].split(_ANY)


def _local(fid: str, name: str) -> str:
    return f"v{fid}\t{name}"


def _merged(sources: Iterable[_Srcs]) -> _Srcs:
    return list(dict.fromkeys(s for srcs in sources for s in srcs))


def live(fid: str, facts: Facts) -> Facts:
    """Drop the reads of own nodes that nothing ever writes, and what then does nothing. Only
    for a body without nested functions, which could write its variables."""
    own = (f"v{fid}\t", f"c{fid}\t", f"d{fid}\t")
    params = next((f for f in facts if f[0] == "P"), ["P", [], "", [], ""])
    given = {f"v{fid}\t{n}" for n in (*params[1], params[2], *params[3], params[4])}
    while True:
        written = given | {f[1] for f in facts if f[0] == "="}
        written |= {f[6] for f in facts if f[0] == "c" and f[6]}

        def kept(sources: _Srcs, known: set[str] = written) -> _Srcs:
            return [s for s in sources if s in known or not s.startswith(own)]

        out: Facts = []
        for fact in facts:
            if fact[0] == "=":
                if srcs := kept(fact[2]):
                    out.append(["=", fact[1], srcs])
            elif fact[0] == "c":
                _, mode, callee, args, kws, stars, dst = fact
                if callee := kept(callee):
                    args = [kept(a) for a in args]
                    kws = {k: v for k, value in kws.items() if (v := kept(value))}
                    out.append(["c", mode, callee, args, kws, kept(stars), dst])
            else:
                out.append(fact)
        if out == facts:
            return out
        facts = out


def pruned(facts: Facts) -> Facts:
    """Drop what can never link anything, and number the temporaries by first use, so that an
    edit which moves no function value leaves the facts exactly as they were."""
    read: set[str] = set()
    for fact in facts:
        if fact[0] == "=":
            read.update(fact[2])
        elif fact[0] == "c":
            read.update(fact[2], *fact[3], *fact[4].values(), fact[5])
    names: dict[str, str] = {}

    def renamed(node: str) -> str:
        if node[:1] != "c":
            return node
        owner = node.rpartition("\t")[0]
        return names.setdefault(node, f"{owner}\t{len(names)}")

    out: Facts = []
    for fact in facts:
        if fact[0] == "=":
            # a result nothing reads
            if fact[1][:1] != "c" or fact[1] in read:
                out.append(["=", renamed(fact[1]), [renamed(s) for s in fact[2]]])
        elif fact[0] == "c":
            _, mode, callee, args, kws, stars, dst = fact
            # a named callee that takes no function and hands nothing on: the names link it
            if (
                mode == 0
                and dst not in read
                and not stars
                and not kws
                and not any(args)
                and all(map(is_const, callee))
            ):
                continue
            out.append(
                [
                    "c",
                    mode,
                    [renamed(s) for s in callee],
                    [[renamed(s) for s in a] for a in args],
                    {k: [renamed(s) for s in v] for k, v in kws.items()},
                    [renamed(s) for s in stars],
                    renamed(dst),
                ]
            )
        else:
            out.append(fact)
    return out


def inert(fid: str, facts: Facts) -> bool:
    """No function value enters or leaves through these facts: nothing else can see them."""
    own = tuple(f"{kind}{fid}" for kind in "vcrd")
    for fact in facts:
        if fact[0] == "=":
            nodes = [fact[1], *fact[2]]
        elif fact[0] == "c":
            groups = (fact[2], *fact[3], *fact[4].values(), fact[5], [fact[6]])
            nodes = [node for group in groups for node in group if node]
        elif fact[0] in ("e", "g"):
            return False
        else:
            continue
        if not all(node.startswith(own) for node in nodes):
            return False
    return True


class Extractor:
    """The facts of one function body: how callable values move through it."""

    def __init__(self, flow: TypeFlow) -> None:
        self.tf = flow
        self.r = flow.r
        # classes whose instances are callable: what building one may hand over
        self.invocable = {
            f.class_name for f in self.r.functions if f.function_name == "__call__" and f.class_name
        }
        # parameter names -> the functions, callable objects and classes that take them
        self.taking: dict[str, list[int]] = {}
        for j, f in enumerate(self.r.functions):
            if f.language == "python" and (
                not f.class_name
                or f.function_name in ("__call__", "__init__")
                or j in self.r.parent
            ):
                names = parameters(f.source_text)
                for n in range(2, len(names) + 1):
                    self.taking.setdefault(",".join(names[:n]), []).append(j)
        # protocols of the project: `__rich_console__` -> the methods of that name
        self.protocols: dict[str, list[int]] = {}
        for j, f in enumerate(self.r.functions):
            if f.class_name and f.language == "python" and self.is_protocol(f.function_name):
                self.protocols.setdefault(f.function_name, []).append(j)
        # attribute names some class body binds to a name
        self.named = {
            key.rpartition(".")[2]
            for refs in dict.values(self.r.value_refs)
            for key in refs
            if "." in key
        }

    def facts(self, i: int) -> Facts:
        """`P` parameters, `=` copies, `c` calls and `e` edges of function `i`."""
        node = self.tf.tree(i)
        frame = self.tf.frame(i) if node is not None else None
        if node is None or frame is None:
            return []
        self.i, self.f = i, self.r.functions[i]
        self.out: Facts = []
        self.temps: dict[int, str] = {}  # id of a Call node -> the node of its result
        a = node.args
        self.out.append(
            [
                "P",
                [p.arg for p in (*a.posonlyargs, *a.args)],
                a.vararg.arg if a.vararg else "",
                [p.arg for p in a.kwonlyargs],
                a.kwarg.arg if a.kwarg else "",
            ]
        )
        self.globals = (
            {n for s in ast.walk(node) if isinstance(s, ast.Global) for n in s.names}
            if "global " in self.f.source_text
            else set()
        )
        positional = [*a.posonlyargs, *a.args]
        defaults = [
            *zip(positional[len(positional) - len(a.defaults) :], a.defaults, strict=True),
            *zip(a.kwonlyargs, a.kw_defaults, strict=True),
        ]
        for arg, default in defaults:
            if default is not None:
                self.copy(_local(self.f.id, arg.arg), self.value(frame, default))
        nodes = self.tf.nodes(i)
        # what a decorator factory builds is applied, not run: its type is not a callable here
        self.factories = {
            id(d)
            for n in nodes
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            for d in n.decorator_list
        }
        for n in nodes:
            if isinstance(n, ast.Call):
                self.call(frame, n)
            elif isinstance(n, ast.Assign):
                for target in n.targets:
                    self.store(frame, target, self.value(frame, n.value))
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                self.store(frame, n.target, self.value(frame, n.value))
            elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
                self.store(frame, n.target, self.value(frame, n.iter))
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                nested = _merged(
                    [
                        [const(self.r.functions[j].id)]
                        for j in self.r.by_file_name.get((self.f.file_path, n.name), [])
                        if self.r.parent.get(j) == i
                    ]
                )
                self.apply_decorators(frame, n.decorator_list, nested)
            elif isinstance(n, ast.Return) and n.value is not None:
                self.copy(f"r{self.f.id}", self.value(frame, n.value))
        self.decorators(frame)
        if i not in self.r.children:
            self.out = live(self.f.id, self.out)
        self.fixtures(frame)
        return pruned(self.out)

    def copy(self, dst: str, srcs: _Srcs) -> None:
        srcs = [s for s in srcs if s != dst]
        if srcs:
            self.out.append(["=", dst, srcs])

    @staticmethod
    def is_protocol(name: str) -> bool:
        return name.startswith("__") and name.endswith("__") and name not in _DATA_MODEL

    def protocol(self, name: str) -> list[int]:
        """Every method a protocol call on an object of unknown class may run."""
        if not self.is_protocol(name):
            return []
        if self.r.tracking:
            self.r.note(f"?N {name}")
        found = self.runnable(self.protocols.get(name, []))
        return found if len(found) <= OVERRIDE_CAP else []

    def store(self, frame: Frame, target: ast.AST, srcs: _Srcs) -> None:
        if not srcs:
            return
        if isinstance(target, ast.Name):
            if target.id in self.globals:
                self.copy(f"g{self.f.file_path}\t{target.id}", srcs)
            else:
                self.copy(_local(self.f.id, target.id), srcs)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for child in target.elts:
                self.store(frame, child, srcs)
        elif isinstance(target, ast.Starred):
            self.store(frame, target.value, srcs)
        elif isinstance(target, ast.Subscript):  # a container holds whatever is put in it
            for dst in self.holders(frame, target.value):
                self.copy(dst, srcs)
        elif isinstance(target, ast.Attribute):
            for base in parts(self.tf.expr(frame, target.value)):
                if base.kind in ("inst", "class"):
                    self.copy(self.attribute_node(base, target.attr), srcs)
                elif base.kind == "module":
                    for path in self.tf.module(base.where, base.name):
                        self.copy(f"g{path}\t{target.attr}", srcs)

    def attribute_node(self, base: Value, name: str) -> str:
        """`obj.name` of a class, shared along its line of single inheritance."""
        where, cls = base.where, base.name
        for path, ancestor, conf in self.r.mro("python", where, cls):
            if conf != "guess":
                where, cls = path, ancestor
        return f"a{where}\t{cls}\t{name}"

    # ── values ──────────────────────────────────────────
    def value(self, frame: Frame, node: ast.AST, depth: int = 0) -> _Srcs:
        """The nodes and constants whose functions `node` may be, or hold as a container."""
        if depth > _DEPTH:
            return []

        def sub(child: ast.AST | None) -> _Srcs:
            return [] if child is None else self.value(frame, child, depth + 1)

        if isinstance(node, ast.Name):
            return self.name(frame, node.id)
        if isinstance(node, ast.Attribute):
            return self.attribute(frame, node)
        if isinstance(node, ast.Call):
            return self.result(node)
        if isinstance(node, ast.Subscript):
            return sub(node.value)
        if isinstance(node, (ast.Await, ast.NamedExpr, ast.Starred)):
            return sub(node.value)
        if isinstance(node, ast.IfExp):
            return _merged([sub(node.body), sub(node.orelse)])
        if isinstance(node, ast.BoolOp):
            return _merged(map(sub, node.values))
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return _merged(map(sub, node.elts))
        if isinstance(node, ast.Dict):
            return _merged(map(sub, node.values))
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return sub(node.elt)
        if isinstance(node, ast.DictComp):
            return sub(node.value)
        return []

    def result(self, node: ast.Call) -> _Srcs:
        temp = self.temps.get(id(node))
        if temp is None:
            temp = self.temps[id(node)] = f"c{self.f.id}\t{len(self.temps)}"
        return [temp]

    def name(self, frame: Frame, name: str) -> _Srcs:
        at: Frame | None = frame
        while at is not None and name not in at.bindings:
            at = at.outer
        f = self.f
        if at is None:
            return self.module_name(name)
        if f.class_name and name in ("self", "cls") and self.tf.is_receiver(at, name):
            return self.instance(Value("inst", f.file_path, f.class_name))
        owner = self.r.functions[at.fn]
        out: _Srcs = []
        variable = False
        declared = False
        for how, what in at.bindings[name]:
            if how == "def":
                out += [
                    const(self.r.functions[j].id)
                    for j in self.r.by_file_name.get((owner.file_path, name), [])
                    if self.r.parent.get(j) == at.fn
                ]
            elif how == "import":
                out += self.module_value(self.tf.imported(owner.file_path, what), what)
            else:
                variable = True
                declared = declared or how == "ann"
        if variable:
            out.append(_local(owner.id, name))
        if declared and self.invocable:  # built ones are followed from where they are built
            out += self.callables(self.tf.name(frame, name))
        return out

    def module_name(self, name: str) -> _Srcs:
        path = self.f.file_path
        target = self.r.imports.get(path, {}).get(name)
        found = self.module_value(self.tf.lookup(path, name), target, name)
        if written := self.r.value_refs.get(path, {}).get(name):  # `handler = other`
            self.copy(f"g{path}\t{name}", self.written(path, written))
        return found

    def module_value(self, value: Value | None, target: str | None, name: str = "") -> _Srcs:
        """A module-level name: the function it is, else the global variable behind it."""
        out = [s for v in parts(value) for s in self.constant(v)]
        if out or (value is not None and value.kind == "module"):
            return out
        path = self.f.file_path
        if target is None:  # a builtin is no variable of this module
            own = name in self.r.value_refs.get(path, {}) or name in self.r.module_vars.get(
                path, {}
            )
            return [f"g{path}\t{name}"] if name and (own or name not in _BUILTINS) else []
        module, real = split_target(target)
        return [f"g{p}\t{real}" for p in self.tf.module(path, module)] if module else []

    def constant(self, value: Value) -> _Srcs:
        if value.kind == "func":
            return [const(self.r.functions[value.name].id)]
        if value.kind == "class":  # calling the class runs its initialiser
            found = self.runnable(self.tf.member(value, "__init__"))
            return [const(self.r.functions[j].id, 1) for j in found]
        return self.callables(value)

    def instance(self, value: Value) -> _Srcs:
        """An object is a callable when its class has `__call__`."""
        found = self.runnable(self.tf.member(value, "__call__"))
        # a stub only declares it: `factory: SomeProtocol`
        return [
            const(self.r.functions[j].id, 1, "@") for j in found if not is_stub(self.r.functions[j])
        ]

    def callables(self, value: Value | None) -> _Srcs:
        return [s for v in parts(value) if v.kind == "inst" for s in self.instance(v)]

    def bound(self, j: int, through_class: bool) -> str:
        g = self.r.functions[j]
        decorators = {d.lstrip("@") for d in g.decorators}
        if "staticmethod" in decorators:
            skip = 0
        else:
            skip = 1 if "classmethod" in decorators or not through_class else 0
        return const(g.id, skip)

    def runnable(self, methods: list[int]) -> list[int]:
        """The methods that calling the attribute runs: not a function nested in one of the
        same name, not a property (its value is what gets called)."""
        functions = self.r.functions
        if any(
            d.endswith((".setter", ".deleter")) or self.tf.is_property(j)
            for j in methods
            for d in ("", *functions[j].decorators)
        ):
            return []
        return [j for j in methods if j not in self.r.parent]

    def attribute(self, frame: Frame, node: ast.Attribute) -> _Srcs:
        head = node.value
        while isinstance(head, ast.Attribute):
            head = head.value
        imports = self.r.imports.get(self.f.file_path, {})
        if (
            isinstance(head, ast.Name)
            and head.id in imports
            and self.tf.submodule(frame, node) is not None
        ):
            return []
        base = self.tf.expr(frame, node.value)
        name = node.attr
        if base is None and (methods := self.protocol(name)):
            return [family((self.r.functions[j].id for j in methods), 1)]
        out: _Srcs = []
        for b in parts(base):
            if b.kind == "module":
                found = self.tf.attribute(b, name)
                if found is not None:
                    out += [s for v in parts(found) for s in self.constant(v)]
                else:
                    out += [f"g{p}\t{name}" for p in self.tf.module(b.where, b.name)]
            elif b.kind in ("inst", "class", "super"):
                if methods := self.tf.member(b, name):
                    if callable_ := self.runnable(methods):
                        out.append(self.bound(callable_[-1], b.kind == "class"))
                else:
                    if self.r.tracking:  # a class body may start naming it
                        self.r.note(f"?N {name}")
                    if name in self.named:
                        self.class_attribute(b, name)
                    out.append(self.attribute_node(b, name))
        return out

    def class_attribute(self, base: Value, name: str) -> None:
        """`name = f` in the body of the class, an ancestor or a subclass of `base`."""
        where, cls = base.where, base.name
        classes = {(where, cls), *((w, c) for w, c, _ in self.r.mro("python", where, cls))}
        classes |= set(self.r.subclasses(where, cls))
        if self.r.tracking:
            self.r.note(f"?N {cls}")
        node = self.attribute_node(base, name)
        for path, owner in sorted(classes):
            if written := self.r.value_refs.get(path, {}).get(f"{owner}.{name}"):
                self.copy(node, self.written(path, written))

    def written(self, path: str, dotted: str) -> _Srcs:
        """The functions and classes the dotted names written at the top of `path` are."""
        found: dict[str, None] = {}
        for name in dotted.split():
            head, *rest = name.split(".")
            value = self.tf.lookup(path, head)
            for part in rest:
                value = self.tf.attribute(value, part)
            found.update((s, None) for v in parts(value) for s in self.constant(v))
        if len(found) <= CAP:
            return list(found)
        skips: dict[str, list[str]] = {}
        for s in found:
            skips.setdefault(s[1:].partition("\t")[0], []).extend(functions_of(s))
        return [family(ids, int(skip)) for skip, ids in skips.items() if len(ids) <= OVERRIDE_CAP]

    # ── calls ───────────────────────────────────────────
    def dotted(self, frame: Frame, func: ast.expr) -> str:
        """`func` as the imports spell it (`functools.partial`), "" for a project name."""
        written = _dotted(func)
        if not written:
            return ""
        head, dot, rest = written.partition(".")
        if head in frame.bindings and all(h != "import" for h, _ in frame.bindings[head]):
            return ""
        path = self.f.file_path
        target = self.r.imports.get(path, {}).get(head)
        if target is None:
            if self.r.by_file_name.get((path, head)) or (path, head) in self.r.classes:
                return ""
            target = head
        elif self.tf.module(path, split_target(target)[0] or target):
            return ""
        return f"{target}{dot}{rest}"

    def passed(self, frame: Frame, node: ast.expr) -> _Srcs:
        """`value` of an argument. Most are data: a constant, or `obj.field` naming no
        function, which is not worth typing `obj` for."""
        # shortcut: `f(self.cb)` hands `cb` on only when some function is called `cb`
        kind = type(node)
        if kind is ast.Constant or (
            kind is ast.Attribute
            and node.attr not in self.tf.function_names  # type: ignore[attr-defined]
        ):
            return []
        return self.value(frame, node)

    def call(self, frame: Frame, node: ast.Call) -> None:
        func = node.func
        dst = self.result(node)[0]
        if isinstance(func, ast.Name):
            tail = self.r.imports.get(self.f.file_path, {}).get(func.id, func.id).rsplit(".", 1)[-1]
        else:
            tail = func.attr if isinstance(func, ast.Attribute) else ""
        if self.r.tracking:  # a class of this name may gain or lose `__call__`
            self.r.note(f"?N {tail}")
        if tail in self.invocable and id(node) not in self.factories:
            self.copy(dst, self.callables(self.tf.expr(frame, node)))
        args: list[_Srcs] = []
        stars: _Srcs = []
        for a in node.args:
            if type(a) is ast.Starred:
                stars += self.passed(frame, a.value)
            else:
                args.append(self.passed(frame, a))
        kws: dict[str, _Srcs] = {}
        for k in node.keywords:
            if k.arg is None:
                stars += self.passed(frame, k.value)
            elif v := self.passed(frame, k.value):
                kws[k.arg] = v
        spelled = self.dotted(frame, func) if tail in _SUMMARISED else ""
        method = func.attr if isinstance(func, ast.Attribute) else ""
        summary = CALLS.get(spelled) or (CALLS.get(f".{method}") if method else None)
        if spelled in PARTIAL and args:
            self.out.append(["c", 2, args[0], args[1:], kws, stars, dst])
            return
        if spelled in IDENTITY and args:
            self.copy(dst, args[-1] if spelled == "typing.cast" else args[0])
            return
        if tail == "getattr" and isinstance(func, ast.Name) and len(node.args) > 1:
            self.copy(dst, _merged([self.looked_up(frame, node), *args[2:]]))
            return
        if spelled in ELEMENTS:
            self.copy(dst, _merged([*args, stars]))
        if method and (method in STORES or method in LOADS):
            self.container(frame, func, method, args, dst)  # type: ignore[arg-type]
        if summary and self.library(frame, node, summary, args, dst):
            return
        callee = self.value(frame, func)
        if callee:
            # what a type or a name already settled is theirs to link: only bind it
            self.out.append(["c", 0, callee, args, kws, stars, dst])
        self.handed(frame, node)
        self.dispatch(frame, func)
        self.by_signature(frame, node, callee)
        self.construction(frame, func)

    def looked_up(self, frame: Frame, node: ast.Call) -> _Srcs:
        """`getattr(x, "name")`, or every method `getattr(x, f"visit_{kind}")` can find."""
        obj, name = node.args[:2]
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            return self.attribute(frame, ast.Attribute(obj, name.value, ast.Load()))
        prefix = built_prefix(name)
        if len(prefix.strip("_")) < 2:  # `f"_{x}"` says nothing
            return []
        found: dict[str, None] = {}
        for base in self.receivers(frame, obj):
            if base.kind != "inst":
                continue
            ancestors = {(w, c) for w, c, _ in self.r.mro("python", base.where, base.name)}
            below = self.subclasses(base.where, base.name)
            for where, cls in sorted({(base.where, base.name)} | ancestors | below):
                if self.r.tracking:  # a method added to the class names it
                    self.r.note(f"?N {cls}")
                methods = [
                    j
                    for j in self.tf.members_of.get((where, cls), [])
                    if self.r.functions[j].function_name.startswith(prefix)
                ]
                found.update((self.r.functions[j].id, None) for j in self.runnable(methods))
        return [family(found, 1)] if found else []

    def holders(self, frame: Frame, node: ast.expr) -> _Srcs:
        """The containers behind `node`: `d[k]` and `d.setdefault(k, [])` are parts of `d`."""
        while True:
            if isinstance(node, ast.Subscript):
                node = node.value
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LOADS
            ):
                node = node.func.value
            else:
                return [s for s in self.value(frame, node) if not is_const(s)]

    def container(
        self, frame: Frame, func: ast.Attribute, method: str, args: list[_Srcs], dst: str
    ) -> None:
        held = [s for s in self.value(frame, func.value) if not is_const(s)]
        if method in STORES:
            for node in self.holders(frame, func.value):
                self.copy(node, _merged(args))
        if method in LOADS:
            self.copy(dst, _merged([held, *args[1:]]))

    def library(
        self,
        frame: Frame,
        node: ast.Call,
        summary: Summary,
        args: list[_Srcs],
        dst: str,
    ) -> bool:
        """`Thread(target=f)`: the library runs `f`, so the caller does."""
        plain = [a for a in node.args if not isinstance(a, ast.Starred)]
        target = next((k.value for k in node.keywords if k.arg == summary.kw), None)
        at = summary.at
        if target is None and at is not None and at < len(plain):
            target = plain[at]
        if target is None:
            return False
        callee = self.value(frame, target)
        if not callee:
            return False
        given: list[_Srcs] = []
        if summary.gets == "rest" and at is not None:
            given = args[at + 1 :]
        elif summary.gets == "args":
            packed = next((k.value for k in node.keywords if k.arg == "args"), None)
            if isinstance(packed, (ast.Tuple, ast.List)):
                given = [self.value(frame, e) for e in packed.elts]
        elif summary.gets == "each":
            given = [self.value(frame, a) for a in plain if a is not target]
        self.out.append(["c", 1, callee, given, {}, [], dst])
        return True

    def subclasses(self, path: str, cls: str) -> set[tuple[str, str]]:
        """(file, class) of every certain subclass of the class `cls` of file `path`."""
        if self.r.tracking:  # a new subclass names its base
            self.r.note(f"?N {cls}")
        return set(self.r.subclasses(path, cls))

    def by_signature(self, frame: Frame, node: ast.Call, callee: _Srcs) -> None:
        """`self.app(environ, start_response)` of an unknown callable: it runs something that
        takes exactly what it is given, by name."""
        func = node.func
        names = [a.id for a in node.args if isinstance(a, ast.Name)]
        if len(names) < 2 or len(names) != len(node.args) or any(map(is_const, callee)):
            return
        if isinstance(func, ast.Name):
            known = frame.bindings.get(func.id, [])
            if not known or any(how in ("def", "class", "import") for how, _ in known):
                return
        elif not isinstance(func, ast.Attribute) or self.is_method(frame, func):
            return
        elif self.dotted(frame, func) and not _dotted(func).startswith("self."):
            return  # a library's
        key = ",".join(names)
        if self.r.tracking:
            self.r.note(f"?S {key}")
        taking = self.r.visible(self.i, self.taking.get(key, []))
        if self.f.file_path not in self.r.tested:  # the suite's own apps and handlers
            taking = [j for j in taking if self.r.functions[j].file_path not in self.r.tested]
        found = sorted({self.r.functions[j].id for j in taking} - {self.f.id})
        if found and len(found) <= OVERRIDE_CAP:
            self.out.append(["e", found])

    def is_method(self, frame: Frame, func: ast.Attribute) -> bool:
        """`x.f` may name a method: it does on x's class, or x is unknown and some class has one."""
        if func.attr not in self.tf.method_names:
            return False
        bases = self.receivers(frame, func.value)
        return not bases or any(
            self.tf.member(b, func.attr) for b in bases if b.kind in ("inst", "class", "super")
        )

    def construction(self, frame: Frame, func: ast.expr) -> None:
        """`cls()`, `type(self)()` and `self.__class__()` may build a subclass."""
        cls = self.f.class_name
        if not cls:
            return
        if isinstance(func, ast.Name):
            bound = func.id == "cls" and "cls" in frame.bindings
            own = bound and self.tf.is_receiver(frame, "cls")
        elif isinstance(func, ast.Call):
            own = _dotted(func.func) == "type" and [_dotted(a) for a in func.args] == ["self"]
        else:
            own = _dotted(func) == "self.__class__"
        if not own:
            return
        if self.r.tracking:
            self.r.note("?N __init__")
        found = {
            self.r.functions[j].id
            for path, name in self.subclasses(self.f.file_path, cls)
            for j in self.runnable(self.r.members("python", name, "__init__", [path]))
        }
        inherited = self.tf.member(Value("inst", self.f.file_path, cls), "__init__")
        found |= {self.r.functions[j].id for j in self.runnable(inherited)}
        if found and len(found) <= OVERRIDE_CAP:
            self.out.append(["e", sorted(found)])

    def dispatch(self, frame: Frame, func: ast.expr) -> None:
        """`x.m()`, and `x()` of an object, may run the override of a subclass of x's class."""
        if isinstance(func, ast.Attribute) and func.attr in self.tf.method_names:
            name = func.attr
            bases = self.receivers(frame, func.value)
        else:
            name = "__call__"
            bases = parts(self.tf.expr(frame, func)) if name in self.tf.method_names else ()
        if name.startswith("__") and name != "__call__" and not self.is_protocol(name):
            return
        found = {self.r.functions[j].id for j in self.protocol(name)} if not bases else set()
        for base in bases:
            if base.kind != "inst" or base.built:  # `Foo()` is exactly a Foo
                continue
            own = set(self.tf.member(base, name))
            if self.r.tracking:  # a new override defines this name
                self.r.note(f"?N {name}")
            found |= {
                self.r.functions[j].id
                for path, cls in self.subclasses(base.where, base.name)
                for j in self.runnable(self.r.members("python", cls, name, [path]))
                if j not in own
            }
        if found and len(found) <= OVERRIDE_CAP:
            self.out.append(["e", sorted(found)])

    def handed(self, frame: Frame, node: ast.Call) -> None:
        """A library given an object of the project may call its methods back, and so may the
        library's own method of a class that extends it: `TextWrapper.fill` runs the override
        of `_wrap_chunks`."""
        func = node.func
        given: list[Value] = []
        if isinstance(func, ast.Attribute):
            if func.attr in LOCAL_METHODS:
                return
            base = self.tf.expr(frame, func.value)
            for b in parts(base):
                if b.kind == "module":
                    continue  # `dotted` tells a library from the project
                if b.kind != "inst" or self.tf.member(b, func.attr):
                    return  # the project's own code, linked as such
                if self.tf.attribute(b, func.attr) is None and self.extends_library(b):
                    given.append(b)
            outside = base is None and func.attr not in self.tf.method_names
        else:
            outside = False
        if outside or "." in self.dotted(frame, func):
            for a in (*node.args, *(k.value for k in node.keywords)):
                # `self` is mostly handed over to be kept or named, not to be called back
                if not isinstance(a, ast.Constant) and _dotted(a) != "self":
                    given += [v for v in parts(self.tf.expr(frame, a)) if v.kind == "inst"]
        for value in given:
            found = self.methods(value)
            if found and len(found) <= CAP:
                self.out.append(["e", sorted(self.r.functions[j].id for j in found)])

    def extends_library(self, value: Value) -> bool:
        """The class, or an ancestor, has a base that is not in the project."""
        classes = [(value.where, value.name)]
        classes += [(w, c) for w, c, _ in self.r.mro("python", value.where, value.name)]
        return any(
            base not in ("object", "Protocol", "ABC", "abc.ABC", "Generic")
            and not self.r.resolve_class("python", where, base, base=True)[1]
            for where, cls in classes
            for base in (
                b.split("[")[0].split("(")[0].strip()
                for b in self.r.bases_file.get((where, "python", cls), [])
            )
        )

    def methods(self, value: Value) -> list[int]:
        """What a library can run by name: the methods and properties of the class."""
        functions = self.r.functions
        return [
            j
            for j in self.tf.members_of.get((value.where, value.name), [])
            if not functions[j].function_name.startswith("__")
            and j not in self.r.parent
            and not any(d.endswith((".setter", ".deleter")) for d in functions[j].decorators)
        ]

    def receivers(self, frame: Frame, node: ast.expr) -> tuple[Value, ...]:
        """The values the object of a method call may be."""
        f = self.f
        if (
            isinstance(node, ast.Name)
            and node.id == "self"
            and f.class_name
            and self.tf.is_receiver(frame if "self" in frame.bindings else None, "self")
        ):
            return (Value("inst", f.file_path, f.class_name),)
        return parts(self.tf.expr(frame, node)) or tuple(self.tf.possible(frame, node))

    def apply_decorators(self, frame: Frame, decorators: list[ast.expr], target: _Srcs) -> None:
        """A decorator is handed the function: its wrapper may call what it was given."""
        for deco in decorators if target else ():
            callee = self.value(frame, deco)
            # applying `@deco` is a call nothing else links; what a factory `@f()` returns
            # runs only as far as it is a function, not an object it built
            factory = isinstance(deco, ast.Call)
            func = deco.func if isinstance(deco, ast.Call) else deco
            if isinstance(func, (ast.Attribute, ast.Name)) and not self.value(frame, func):
                self.registered(frame, func, target)
            if callee:
                self.out.append(["c", 4 if factory else 1, callee, [target], {}, [], ""])

    def registered(self, frame: Frame, func: ast.expr, target: _Srcs) -> None:
        """`@app.route(..)` of a library: it keeps the function, to run it later."""
        spelled = self.dotted(frame, func)
        name = func.attr if isinstance(func, ast.Attribute) else spelled.rsplit(".", 1)[-1]
        # a library's: either its object's method or a name imported from outside
        if name in REGISTRARS and (spelled or isinstance(func, ast.Attribute)):
            self.out.append(["g", sorted(t.partition("\t")[2] for t in target if is_const(t))])

    def fixtures(self, frame: Frame) -> None:
        """A test or fixture asks for a pytest fixture by naming it as a parameter."""
        f = self.f
        if not (f.function_name.startswith("test") or any("fixture" in d for d in f.decorators)):
            return
        a = frame.node.args
        found = [
            self.r.functions[j].id
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs)
            if (j := self.tf.fixture_function(self.i, arg.arg)) is not None
        ]
        if found:
            self.out.append(["g", sorted(found)])

    def decorators(self, frame: Frame) -> None:
        """Bind the function's own decorators when no function defines it (its enclosing one
        does that otherwise). The import runs them, so there is no caller to link."""
        f = self.f
        if not f.decorators or self.r.parent.get(self.i) is not None:
            return
        outer = Frame(frame.fn, frame.node, {}, None)
        written = []
        for text in f.decorators:
            try:
                written.append(ast.parse(text.lstrip("@"), mode="eval").body)
            except (SyntaxError, ValueError):
                continue
        for deco in written:
            if isinstance(deco, ast.Call) and (factory := self.value(outer, deco.func)):
                temp = f"d{f.id}\t{len(self.out)}"
                args = [self.value(outer, a) for a in deco.args]
                self.out.append(["c", 3, factory, args, {}, [], temp])
                callee = [temp]
            else:
                callee = self.value(outer, deco)
            if callee:
                target = [const(f.id, 1 if f.class_name else 0)]
                self.out.append(["c", 3, callee, [target], {}, [], ""])


class Solver:
    """Worklist to a fixpoint over the facts of every function. A node that would hold more
    than `CAP` functions holds none, and neither does what it flows into."""

    def __init__(self, facts: dict[str, Facts]) -> None:
        self.facts = facts
        self.calls: list[tuple[str, list[Any]]] = []  # (caller, fact)
        self.params = {i: fs[0][1:] for i, fs in facts.items() if fs and fs[0][0] == "P"}
        self.points: dict[str, dict[str, None]] = {}  # ordered sets: same answer every run
        self.top: set[str] = set()
        self.next: dict[str, dict[str, None]] = {}
        self.waiting: dict[str, list[list[Any]]] = {}  # callee node -> its calls
        self.done: set[tuple[int, str]] = set()  # (call, constant) already bound
        self.todo: list[str] = []
        self.queued: set[str] = set()
        # parameters a function returns as they are: its callers get their own argument back,
        # not what every caller passed
        self.returns: dict[str, set[str]] = {}
        for fid, fs in facts.items():
            if fid not in self.params:
                continue
            positional, vararg, keywords, kwarg = self.params[fid]
            own = {_local(fid, n): n for n in (*positional, vararg, *keywords, kwarg) if n}
            for fact in fs:
                if fact[0] == "=" and fact[1] == f"r{fid}":
                    self.returns.setdefault(fid, set()).update(own[s] for s in fact[2] if s in own)

    def push(self, node: str) -> None:
        if node not in self.queued:
            self.queued.add(node)
            self.todo.append(node)

    def overflow(self, node: str) -> None:
        if node not in self.top:
            self.top.add(node)
            self.points[node] = {}
            self.push(node)

    def add(self, node: str, values: Iterable[str]) -> None:
        if node in self.top:
            return
        held = self.points.setdefault(node, {})
        before = len(held)
        held.update(dict.fromkeys(values))
        if len(held) > CAP:
            self.overflow(node)
        elif len(held) != before:
            self.push(node)

    def edge(self, src: str, dst: str) -> None:
        if is_const(src):
            self.add(dst, (src,))
            return
        targets = self.next.setdefault(src, {})
        if dst in targets:
            return
        targets[dst] = None
        if src in self.top:
            self.overflow(dst)
        elif held := self.points.get(src):
            self.add(dst, held)

    def bind(self, call: list[Any], value: str) -> None:
        """Function `value` reaches the callee of `call`: pass the arguments, take the result."""
        for fid in functions_of(value):
            self.bind_one(call, value, fid)

    def bind_one(self, call: list[Any], value: str, fid: str) -> None:
        _, mode, _, args, kws, stars, dst = call
        skip_text = value[1:].partition("\t")[0]
        params = self.params.get(fid)
        if params is None:
            return
        skip = int(skip_text)
        positional, vararg, keywords, kwarg = params

        back = self.returns.get(fid, ()) if dst and mode != 2 else ()

        def into(name: str, srcs: _Srcs) -> None:
            if name:
                for src in srcs:
                    self.edge(src, _local(fid, name))
                    if name in back:
                        self.edge(src, dst)

        for k, srcs in enumerate(args, skip):
            into(positional[k] if k < len(positional) else vararg, srcs)
        for name, srcs in kws.items():
            into(name if name in positional or name in keywords else kwarg, srcs)
        if stars:
            for name in (*positional[skip + len(args) :], vararg):
                into(name, stars)
        if not dst:
            return
        if mode == 2:
            self.add(dst, (const(fid, skip + len(args)),))
        else:
            self.edge(f"r{fid}", dst)

    def solve(self) -> None:
        for caller, facts in self.facts.items():
            for fact in facts:
                if fact[0] == "=":
                    fid = fact[1][1:]
                    handed = (
                        {_local(fid, n) for n in self.returns.get(fid, ())}
                        if fact[1][0] == "r"
                        else ()
                    )
                    for src in fact[2]:
                        if src not in handed:
                            self.edge(src, fact[1])
                elif fact[0] == "c":
                    self.calls.append((caller, fact))
        for n, (_, call) in enumerate(self.calls):
            for src in call[2]:
                if not is_const(src):
                    self.waiting.setdefault(src, []).append([n, call])
        for n, (_, call) in enumerate(self.calls):
            for src in call[2]:
                if is_const(src):
                    self.apply(n, call, src)
        while self.todo:
            node = self.todo.pop()
            self.queued.discard(node)
            if node in self.top:
                for dst in self.next.get(node, ()):
                    self.overflow(dst)
                continue
            held = list(self.points.get(node, ()))
            for dst in [*self.next.get(node, ())]:
                self.add(dst, held)
            for n, call in self.waiting.get(node, ()):
                for value in held:
                    self.apply(n, call, value)

    def held(self, node: str) -> bool:
        return node in self.top or bool(self.points.get(node))

    def heldall(self) -> Iterator[str]:
        yield from self.top
        yield from (node for node, values in self.points.items() if values)

    def bindings(self) -> Iterator[tuple[str, str, list[Any]]]:
        """(caller, function it was found to run, the call)."""
        for n, value in self.done:
            caller, call = self.calls[n]
            for fid in functions_of(value):
                yield caller, fid, call

    def passes(self, call: list[Any], fid: str, returned: Callable[[str], bool]) -> bool:
        """A function value goes into `fid` through this call, or may come back out."""
        _, mode, _, args, kws, stars, dst = call
        if dst and (mode == 2 or returned(f"r{fid}")):
            return True
        return any(is_const(s) or self.held(s) for a in (*args, *kws.values(), stars) for s in a)

    def apply(self, n: int, call: list[Any], value: str) -> None:
        if (n, value) not in self.done:
            self.done.add((n, value))
            self.bind(call, value)

    def links(self, fid: str) -> list[list[Any]]:
        """[function, n, kind] for what the sites of `fid` can run ("CALLS", one of `n`
        candidates at its surest site) or hand to a library to run later ("REF")."""
        out: dict[str, int] = {}
        kept: dict[str, None] = {}

        def note(target: str, n: int) -> None:
            out[target] = min(n, out.get(target, n))

        for fact in self.facts.get(fid, ()):
            if fact[0] == "g":
                kept.update(dict.fromkeys(fact[1]))
            elif fact[0] == "e":  # overrides: the method itself is the other candidate
                for t in fact[1]:
                    note(t, len(fact[1]) + 1)
            elif fact[0] == "c" and fact[1] not in (2, 3):
                found: dict[str, None] = {}
                for src in fact[2]:
                    if not is_const(src):
                        if src in self.top:
                            logger.debug("call in %s not linked: over %d targets", fid, CAP)
                        held = self.points.get(src, {})
                        found.update((v, None) for v in held if not (fact[1] == 4 and v[0] == "@"))
                    elif fact[1] == 1:
                        found[src] = None
                if len(found) <= CAP:
                    ids = [fid for v in found for fid in functions_of(v)]
                    for fid_ in ids:
                        note(fid_, min(len(ids), CAP))
        return [[t, n, "CALLS"] for t, n in out.items()] + [
            [t, 1, "REF"] for t in kept if t not in out
        ]


def solve(facts: dict[str, Facts], order: Sequence[str]) -> dict[str, list[list[Any]]]:
    """caller id -> its `Solver.links`, for the functions of `order` that have any."""
    solver = Solver({i: facts[i] for i in order if i in facts})
    solver.solve()
    return {i: found for i in order if (found := solver.links(i))}


# What a solved run leaves for the next. Functions that share a node holding a value, or pass
# one to each other, form a group whose solution depends on no function outside it.
#   "comp": function -> group, "nodes": node holding a value -> group,
#   "reads": node holding none -> the functions that would see one appear
State = dict[str, Any]


def _owner(node: str) -> str:
    return node[1:].partition("\t")[0] if node[0] in "vrcd" else ""


def _mentioned(facts: Facts) -> Iterator[str]:
    for fact in facts:
        if fact[0] == "=":
            groups: Iterable[_Srcs] = ([fact[1]], fact[2])
        elif fact[0] == "c":
            groups = (fact[2], *fact[3], *fact[4].values(), fact[5], [fact[6]])
        else:
            continue
        yield from (node for group in groups for node in group if node and not is_const(node))


def _regroup(solver: Solver, solved: set[str], state: State) -> State:
    """`state` with the groups of the `solved` functions made again from `solver`."""
    dropped = {state["comp"][i] for i in solved if i in state["comp"]}
    comp = {i: n for i, n in state["comp"].items() if i not in solved}
    nodes = {node: n for node, n in state["nodes"].items() if n not in dropped}
    reads = {
        node: kept
        for node, readers in state["reads"].items()
        if (kept := [i for i in readers if i not in solved])
    }
    parent: dict[str, str] = {}

    def find(key: str) -> str:
        while (up := parent.setdefault(key, key)) != key:
            parent[key] = key = parent.setdefault(up, up)
        return key

    held: dict[str, str] = {}  # node -> a function of its group
    for fid, facts in solver.facts.items():
        for node in _mentioned(facts):
            if solver.held(node):
                held[node] = fid
                parent[find(fid)] = find(node)
                # a nested function reads what callers of the enclosing one passed it
                if (owner := _owner(node)) in solver.facts:
                    parent[find(owner)] = find(node)
            elif _owner(node) != fid:
                reads.setdefault(node, []).append(fid)
    for caller, fid, call in solver.bindings():
        if fid in solver.facts and solver.passes(call, fid, solver.held):
            parent[find(caller)] = find(fid)
        if call[6] and not solver.held(f"r{fid}"):  # would see it return something
            reads.setdefault(f"r{fid}", []).append(caller)
    number = max([0, *comp.values()]) + 1
    numbers: dict[str, int] = {}
    for key in [*parent]:
        if key in solver.facts:
            comp[key] = numbers.setdefault(find(key), number + len(numbers))
    for node, fid in held.items():
        nodes[node] = comp[fid]
    return {"comp": comp, "nodes": nodes, "reads": reads}


def update(
    load: Callable[[str], Facts],
    order: Sequence[str],
    changed: set[str],
    state: State | None,
) -> tuple[dict[str, list[list[Any]]], State]:
    """Solve again only what the `changed` functions (new, removed, or moving values
    differently) can reach since `state` was made; all of `order` without one. Returns the
    links of every function solved (the others keep theirs) and the state for the next run."""
    known = set(order)
    solved: set[str] = set()
    members: dict[int, list[str]] = {}
    old: State = state or {"comp": {}, "nodes": {}, "reads": {}}
    for fid, n in old["comp"].items():
        members.setdefault(n, []).append(fid)
    facts: dict[str, Facts] = {}

    def grow(ids: Iterable[str]) -> None:
        for fid in ids:
            if fid not in solved:
                solved.update(members.get(old["comp"].get(fid, 0), ()), (fid,))

    grow(changed if state else order)
    looked: set[str] = set()
    while True:
        for fid in order:
            if fid in solved and fid not in facts:
                facts[fid] = load(fid)
        solver = Solver({i: facts[i] for i in order if i in solved})
        solver.solve()
        pull: set[str] = set()
        groups: set[int] = set()  # to solve with this one
        if len(solved & known) < len(known):
            # a value where another function looks: its group must be solved with this one
            for node in solver.heldall():
                pull.add(_owner(node))
                groups.add(old["nodes"].get(node, 0))
                pull.update(old["reads"].get(node, ()))
            # a value another function put where this one looks
            for fid in solver.facts.keys() - looked:
                looked.add(fid)
                groups.update(old["nodes"].get(node, 0) for node in _mentioned(facts[fid]))
            for _, fid, call in solver.bindings():
                if fid not in solved and solver.passes(call, fid, old["nodes"].__contains__):
                    pull.add(fid)
        for n in groups:
            pull.update(members.get(n, ()))
        if not (pull := (pull & known) - solved):
            break
        grow(pull)
    logger.debug("value flow solved %d of %d functions", len(solver.facts), len(order))
    return {i: solver.links(i) for i in solver.facts}, _regroup(solver, solved, old)
