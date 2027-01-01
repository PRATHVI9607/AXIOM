# Per-function effect summaries (Python), change classification and summary-diff impact.
"""A summary is what others can observe of a function: its result, what it mutates and writes,
what it raises, its signature. `classify_change` compares two of them; `impact` walks the graph
forward only along the channels that differ. Bodies are analysed on demand, per function.

A channel is "signature", "return", "effect" (I/O with no state key), "mutate:<param>",
"write:<artifact>" or "raise:<exception>".

Dependencies are bipartite: functions `produce` and `consume` artifacts with language-neutral
keys (see `artifact_key`), and g depends on f when f produces what g consumes. State, config,
table, file, event, topic and route artifacts link without a call; `type:` and `exc:` ones are
followed along call edges, where the value or exception actually travels.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import fnmatch
import functools
import hashlib
import posixpath
import re
import sys
import warnings
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from axiom.facts.model import Fact
from axiom.facts.store import FactStore
from axiom.services.ast_service import ParsedFunction
from axiom.services.gnn_service import IntentGraph
from axiom.services.taint import _dotted
from axiom.services.type_flow import _bindings, _walk

_Def = (ast.FunctionDef, ast.AsyncFunctionDef)
# a branch that raises does not change what is returned: callers see that as the exception
_EXITS = (ast.Return, ast.Break, ast.Continue)
_LOG_ROOTS = frozenset({"logger", "logging", "log", "_log", "_logger", "LOG", "LOGGER"})
_MUTATORS = frozenset(
    (
        "append",
        "extend",
        "insert",
        "remove",
        "pop",
        "popitem",
        "clear",
        "add",
        "discard",
        "update",
        "setdefault",
        "sort",
        "reverse",
        "__setitem__",
        "__delitem__",
        "appendleft",
        "popleft",
        "write",
        "writelines",
        "put",
        "push",
    )
)
_ORM_BASES = frozenset({"Model", "Base", "DeclarativeBase", "SQLModel"})
_ORM_WRITES = frozenset(
    (
        "create",
        "update",
        "delete",
        "bulk_create",
        "bulk_update",
        "get_or_create",
        "update_or_create",
        "insert",
        "save",
    )
)
_HTTP = frozenset({"get", "post", "put", "delete", "patch", "head"})
_HTTP_CLIENTS = frozenset({"requests", "httpx", "client", "session", "api"})
_EMIT = {"emit": "event", "dispatch": "event", "publish": "topic", "send_task": "topic"}
_LISTEN = {"on": "event", "subscribe": "topic"}
_PARAMETER = re.compile(r"\$\{[^}]*\}|<[^>]*>|\{[^}]*\}|(?<=/):\w+")
_SQL_TABLE = re.compile(r"\b(FROM|JOIN|INTO|UPDATE)\s+[`\"]?([A-Za-z_]\w*)", re.IGNORECASE)
_SQL = re.compile(r"^\s*(SELECT|INSERT|UPDATE|DELETE|WITH)\b", re.IGNORECASE)
PRODUCED = ("writes", "raises", "produces")  # fact kinds of what a function produces
CONSUMED = ("reads", "catches", "consumes")
_STATEFUL = ("state", "config", "table", "file")
_STANDALONE = re.compile(r"^\w+\s*=\s*(?:\w+\.)?(?:Flask|FastAPI)\(", re.MULTILINE)
WIDTH = 30  # consumers of one artifact the impact walk follows; replay decides the default
_QUERY_FUNCS = {"select": "reads", "query": "reads", "insert": "writes", "update": "writes"}


def artifact_key(kind: str, name: str, method: str = "") -> str:
    """The stable key of an artifact, the same whichever language produced it."""
    name = name.strip()
    if kind == "route":
        path = re.sub(r"^[a-z]+://[^/]*", "", name).split("?")[0].split("#")[0]
        path = re.sub("//+", "/", "/" + _PARAMETER.sub("{}", path).strip("/"))
        return sys.intern(f"route:{(method or 'GET').upper()} {path}")
    if kind == "table":
        name = name.lower()
    elif kind == "file":
        name = posixpath.normpath(name)
    return sys.intern(f"{kind}:{name}")


def dynamic(key: str) -> bool:
    """A key built at run time: low confidence, and left out of default walks."""
    return "*" in key


def _item(name: str) -> tuple[str, str]:
    """`mod.Cls.field[KEY]` -> ("mod.Cls.field", "KEY")."""
    name, _, item = name.partition("[")
    return name, item.rstrip("]")


def _matches(produced: str, consumed: str, related: Callable[[str, str], bool]) -> bool:
    """Whether a consumer of `consumed` sees a change of `produced`."""
    if produced == consumed:
        return True
    kind, _, a = produced.partition(":")
    other, _, b = consumed.partition(":")
    if kind != other:
        return False
    if kind == "state":  # the same field seen through a base or a subclass
        (a, item_a), (b, item_b) = _item(a), _item(b)
        (owner, _, field_a), (sub, _, field_b) = a.rpartition("."), b.rpartition(".")
        same_item = not item_a or not item_b or item_a == item_b  # "" is the whole field
        return field_a == field_b and same_item and (owner == sub or related(owner, sub))
    if kind == "table":
        (t, _, col), (u, _, other_col) = a.partition("."), b.partition(".")
        return t == u and (col in ("", "*") or other_col in ("", "*", col))
    if kind in ("file", "config"):
        return fnmatch.fnmatchcase(a, b) or fnmatch.fnmatchcase(b, a)
    return False


@dataclass(frozen=True)
class Summary:
    """What a function's callers can observe. JSON-serialisable through `to_dict`."""

    signature: str
    positional: tuple[str, ...]
    keyword_only: tuple[str, ...]
    required: tuple[str, ...]
    variadic: tuple[bool, bool]
    return_annotation: str
    return_deps: tuple[str, ...]
    mutates: tuple[str, ...]
    reads: tuple[str, ...]
    writes: tuple[str, ...]
    raises: tuple[str, ...]
    catches: tuple[str, ...]
    produces: tuple[str, ...]  # artifact keys
    consumes: tuple[str, ...]
    shapes: dict[str, str] = field(default_factory=dict)  # channel -> hash of its slice

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict."""
        return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items()}


@dataclass(frozen=True)
class Change:
    """A changed function: which kinds of contract moved, and along which channels."""

    function_id: str
    kinds: tuple[str, ...]
    channels: tuple[str, ...]
    compatible: bool = True  # old calls still bind to the new signature


@dataclass(frozen=True)
class Impact:
    """One affected function."""

    function_id: str
    channel: str
    reason: str


@dataclass
class _Stmt:
    kind: str
    exprs: list[ast.AST]
    ctrl: tuple[int, ...]
    arm: str
    handled: tuple[str, ...]  # exception names caught by enclosing `try` / `pytest.raises`
    defs: set[str] = field(default_factory=set)
    uses: set[str] = field(default_factory=set)
    sinks: set[str] = field(default_factory=set)
    reads: set[str] = field(default_factory=set)
    raised: set[str] = field(default_factory=set)
    calls: list[ast.Call] = field(default_factory=list)
    ignored: ast.Call | None = None  # the call of a bare `f()` statement


def ancestors(name: str, bases: Mapping[str, Sequence[str]]) -> set[str]:
    """`name` and every base class of it, builtin exceptions included."""
    seen: set[str] = set()
    todo = [name]
    while todo:
        cls = todo.pop()
        if cls in seen:
            continue
        seen.add(cls)
        todo += [b.rsplit(".", 1)[-1] for b in bases.get(cls, ())]
        builtin = getattr(builtins, cls, None)
        if cls not in bases and isinstance(builtin, type):
            seen.update(k.__name__ for k in builtin.__mro__[:-1])
    return seen


def _caught(exc: str, handled: Iterable[str], bases: Mapping[str, Sequence[str]]) -> bool:
    return bool(ancestors(exc, bases) & set(handled))


def _names(node: ast.expr | None) -> list[str]:
    """Exception names of a handler type or a raised expression."""
    if node is None:
        return ["BaseException"]
    if isinstance(node, ast.Tuple):
        return [n for e in node.elts for n in _names(e)]
    if isinstance(node, ast.Call):
        node = node.func
    name = _dotted(node).rsplit(".", 1)[-1]
    return [name if name[:1].isupper() else "Exception"]


def _root(node: ast.AST) -> tuple[str, str]:
    """(base name, first attribute) of `a.b.c[d]` -> ("a", "b")."""
    attr = ""
    while isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred, ast.Call)):
        if isinstance(node, ast.Attribute):
            attr = node.attr
        node = node.func if isinstance(node, ast.Call) else node.value
    return (node.id if isinstance(node, ast.Name) else ""), attr


def _literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _pattern(node: ast.AST | None) -> str | None:
    """A literal, or an f-string with its holes as `*`."""
    if isinstance(node, ast.JoinedStr):
        return "".join(_literal(v) or "*" for v in node.values)
    return _literal(node)


def _writes_nothing(call: ast.Call) -> bool:
    """`stream.write(b"")` probes writability; printing to stdout changes no state."""
    if _dotted(call.func).rsplit(".", 2)[-2:-1] in (["stdout"], ["stderr"]):
        return True
    return (
        len(call.args) == 1
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value in ("", b"")
        and _dotted(call.func).endswith("write")
    )


def _routes(decorator: str, prefixes: Mapping[str, str] | None = None) -> list[str]:
    """Route keys a decorator such as `@app.route("/a", methods=["POST"])` serves."""
    try:
        node = ast.parse(decorator.lstrip("@"), mode="eval").body
    except (SyntaxError, ValueError):
        return []
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
        return []
    verb, path = node.func.attr, _literal(node.args[0])
    if path is None or verb not in _HTTP | {"route"}:
        return []
    base = (prefixes or {}).get(_dotted(node.func.value), "")
    path = f"{base.rstrip('/')}/{path.lstrip('/')}" if base else path
    methods = [verb] if verb != "route" else ["GET"]
    for k in node.keywords:
        if k.arg == "methods" and isinstance(k.value, (ast.List, ast.Tuple)):
            methods = [m for e in k.value.elts if (m := _literal(e))]
    return [artifact_key("route", path, m) for m in methods]


class Body:
    """The statement layer of one function: def-use and control dependence."""

    def __init__(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        class_name: str = "",
        module: str = "",
        global_keys: Mapping[str, str] | None = None,
        qualify: Callable[[str], str] | None = None,
        bases: Mapping[str, Sequence[str]] | None = None,
        decorators: Sequence[str] = (),
        prefixes: Mapping[str, str] | None = None,  # router or blueprint variable -> base path
    ) -> None:
        self.node, self.class_name, self.module = node, class_name, module
        self.bases = bases or {}
        self.qualify = qualify or (lambda name: f"{module}.{name}".lstrip("."))
        a = node.args
        self.params = [
            p.arg
            for p in (*a.posonlyargs, *a.args, a.vararg, *a.kwonlyargs, a.kwarg)
            if p is not None
        ]
        bound = _bindings(node, _walk(node))
        declared = {
            n for g in ast.walk(node) if isinstance(g, (ast.Global, ast.Nonlocal)) for n in g.names
        }
        handlers = {h.name for h in ast.walk(node) if isinstance(h, ast.ExceptHandler) and h.name}
        self.locals = (set(bound) | handlers) - set(self.params) - declared
        shared = {**{n: artifact_key("state", f"{module}.{n}") for n in declared}}
        shared.update(global_keys or {})
        self.globals = {
            n: k for n, k in shared.items() if n not in self.locals and n not in self.params
        }
        # parameter -> the repository class it is annotated with
        self.typed: dict[str, str] = {}
        for p in (*a.posonlyargs, *a.args, *a.kwonlyargs):
            hint = _dotted(p.annotation) if p.annotation else ""
            hint = hint or _literal(p.annotation) or ""
            if hint.rsplit(".", 1)[-1] in self.bases:
                self.typed[p.arg] = hint.rsplit(".", 1)[-1]
        # local or parameter -> the ORM model it holds an instance of
        self.instances: dict[str, str] = {}
        self.own: set[str] = set()  # locals holding a row made here
        for name, ways in bound.items():
            for how, what in ways:
                if how not in ("expr", "ann") or what is None:
                    continue
                head = what.func if isinstance(what, ast.Call) else what
                made = _dotted(head).split(".")
                if isinstance(what, ast.Call) and (made[-1] == "create" or self.is_model(made[-1])):
                    self.own.add(name)
                for part in _dotted(head).split("."):
                    if self.is_model(part):
                        self.instances[name] = part
        self.stmts: list[_Stmt] = []
        self.catches: set[str] = set()
        self.routes = [r for d in decorators for r in _routes(d, prefixes)]
        self._flatten(node.body, (), "", ())
        self._kill()
        self._narrow()
        self.decorators = tuple(decorators)
        # artifacts consumed by the whole body: event receivers
        self.listens: set[str] = set()
        for d in decorators:
            found = re.match(r"@?(?:[\w.]*\.)?(receiver|on|subscribe)\(\s*['\"]?([\w.:-]+)", d)
            if found:
                kind = "topic" if found[1] == "subscribe" else "event"
                self.listens.add(artifact_key(kind, found[2].rsplit(".", 1)[-1]))

    def _kill(self) -> None:
        """A field the function has just assigned itself is not consumed from elsewhere."""
        own: set[str] = set()
        prefix = f"state:{self.qualify(self.class_name)}." if self.class_name else ""
        for st in self.stmts:
            st.reads -= own
            if any(_root(c.func)[0] == "self" for c in st.calls):
                own = set()  # a method may assign it again
            if st.ctrl or st.handled or st.kind not in ("Assign", "AnnAssign"):
                continue
            node: Any = st.exprs[0]
            for t in node.targets if st.kind == "Assign" else [node.target]:
                if prefix and isinstance(t, ast.Attribute) and _dotted(t.value) == "self":
                    own.add(prefix + t.attr)

    def is_model(self, name: str) -> bool:
        return name in self.bases and bool((ancestors(name, self.bases) - {name}) & _ORM_BASES)

    # ── statements ──────────────────────────────────────
    def _add(
        self,
        kind: str,
        exprs: Sequence[ast.AST | None],
        ctrl: tuple[int, ...],
        arm: str,
        handled: tuple[str, ...],
    ) -> int:
        st = _Stmt(kind, [e for e in exprs if e is not None], ctrl, arm, handled)
        self.stmts.append(st)
        for e in st.exprs:
            self._scan(st, e)
        return len(self.stmts) - 1

    def _flatten(
        self, body: list[ast.stmt], ctrl: tuple[int, ...], arm: str, handled: tuple[str, ...]
    ) -> None:
        for s in body:
            header = None
            if isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant):
                continue  # docstring
            if isinstance(s, (ast.If, ast.While)):
                header = self._add(type(s).__name__, [s.test], ctrl, arm, handled)
                self._flatten(s.body, (*ctrl, header), "t", handled)
                self._flatten(s.orelse, (*ctrl, header), "f", handled)
            elif isinstance(s, (ast.For, ast.AsyncFor)):
                header = self._add("For", [s.iter, s.target], ctrl, arm, handled)
                self._flatten(s.body, (*ctrl, header), "t", handled)
                self._flatten(s.orelse, (*ctrl, header), "f", handled)
            elif isinstance(s, (ast.With, ast.AsyncWith)):
                items: list[ast.AST | None] = []
                inner = handled
                for item in s.items:
                    items += [item.context_expr, item.optional_vars]
                    call = item.context_expr
                    if isinstance(call, ast.Call) and _dotted(call.func).endswith(
                        ("raises", "suppress")
                    ):
                        inner += tuple(n for a in call.args for n in _names(a))
                self.catches.update(inner[len(handled) :])
                self._add("With", items, ctrl, arm, handled)
                self._flatten(s.body, ctrl, arm, inner)
            elif isinstance(s, ast.Try) or type(s).__name__ == "TryStar":
                t: Any = s
                names = tuple(n for h in t.handlers for n in _names(h.type))
                self.catches.update(names)
                self._flatten(t.body, ctrl, arm, handled + names)
                for h in t.handlers:
                    head = self._add("Except", [h.type], ctrl, arm, handled)
                    self.stmts[head].raised.update(_names(h.type))
                    if h.name:
                        self.stmts[head].defs.add(h.name)
                    self._flatten(h.body, (*ctrl, head), "t", handled)
                self._flatten(t.orelse, ctrl, arm, handled)
                self._flatten(t.finalbody, ctrl, arm, handled)
            elif isinstance(s, ast.Match):
                header = self._add("Match", [s.subject], ctrl, arm, handled)
                for i, case in enumerate(s.cases):
                    head = self._add("Case", [case.pattern, case.guard], (*ctrl, header), "", ())
                    self._flatten(case.body, (*ctrl, header, head), str(i), handled)
            elif isinstance(s, (*_Def, ast.ClassDef)):
                i = self._add("Def", [], ctrl, arm, handled)
                st = self.stmts[i]
                st.exprs = [s]
                st.defs.add(s.name)
                st.uses.update(n.id for n in ast.walk(s) if isinstance(n, ast.Name))
            else:
                self._simple(s, ctrl, arm, handled)
            if header is not None and any(isinstance(n, _EXITS) for n in ast.walk(s)):
                ctrl = (*ctrl, header)  # what follows runs only if the branch did not leave

    def _simple(
        self, s: ast.stmt, ctrl: tuple[int, ...], arm: str, handled: tuple[str, ...]
    ) -> None:
        value = s.value if isinstance(s, ast.Expr) else None
        if isinstance(value, ast.Await):
            value = value.value
        if isinstance(value, ast.Call) and _root(value.func)[0] in _LOG_ROOTS:
            return  # logging is not part of any contract
        i = self._add(type(s).__name__, [s], ctrl, arm, handled)
        st = self.stmts[i]
        if isinstance(s, ast.Return):
            st.sinks.add("return")
            st.sinks.update(f"write:{r}" for r in self.routes)
        elif isinstance(s, (ast.Raise, ast.Assert)):
            if isinstance(s, ast.Assert):
                names = ["AssertionError"]
            elif s.exc is None:
                names = [n for c in ctrl for n in self.stmts[c].raised] or ["Exception"]
            else:
                names = _names(s.exc)
            st.raised.update(names)
            if any(not _caught(n, handled, self.bases) for n in names):
                st.sinks.add("raise")
        targets: list[ast.expr] = []
        if isinstance(s, (ast.Assign, ast.Delete)):
            targets = list(s.targets)
        elif isinstance(s, (ast.AugAssign, ast.AnnAssign)):
            targets = [s.target]
        while targets:
            t = targets.pop()
            if isinstance(t, (ast.Tuple, ast.List)):
                targets += t.elts
                continue
            self._store(st, t)
        if isinstance(value, ast.Call):
            st.ignored = value
            self._bare(st, value)

    def _bare(self, st: _Stmt, call: ast.Call) -> None:
        """A call made for what it does, not for what it returns."""
        func = call.func
        name = func.id if isinstance(func, ast.Name) else _root(func)[0]
        if isinstance(func, ast.Attribute) and name and name != "self":
            st.defs.add(name)  # it may change its receiver
        if name in self.locals and isinstance(func, ast.Attribute):
            return
        keyed = any(s.startswith(("write:", "mutate:")) for s in st.sinks)
        if not (keyed and isinstance(func, ast.Attribute) and func.attr in _MUTATORS):
            st.sinks.add("effect")

    def _store(self, st: _Stmt, target: ast.expr) -> None:
        """Classify an assignment or deletion target."""
        if isinstance(target, ast.Name):
            st.defs.add(target.id)
            if target.id in self.globals:
                st.sinks.add(f"write:{self.globals[target.id]}")
            return
        if isinstance(target, ast.Starred):
            self._store(st, target.value)
            return
        name, attr = _root(target)
        if name:
            st.defs.add(name)
        if isinstance(target, ast.Subscript):
            key = _pattern(target.slice)
            if _dotted(target.value) == "os.environ":
                st.sinks.add(f"write:config:{key or '*'}")
                return
        item = ""
        if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute):
            item = _literal(target.slice) or ""
            if not item and name in self.typed:  # one unknown entry of another object's field
                item = "*"
        self._touch(st, name, attr, "write", item)

    def _touch(self, st: _Stmt, name: str, attr: str, how: str, item: str = "") -> None:
        """A change (`how="write"`) of what `name.attr` (or its literal key `item`) holds."""
        item = f"[{item}]" if item else ""
        if name == "self" and attr:
            st.sinks.add(f"{how}:state:{self.qualify(self.class_name)}.{attr}{item}")
        elif name == "settings" and attr:
            st.sinks.add(f"{how}:config:{attr}")
        elif name in self.instances or self.is_model(name):
            model = self.instances.get(name, name)
            column = f".{attr}" if attr and attr != "objects" else ""
            st.sinks.add(f"{how}:{artifact_key('table', model + column)}")
            if name in self.params:
                st.sinks.add(f"mutate:{name}")
        elif name in self.params and name not in ("self", "cls"):
            st.sinks.add(f"mutate:{name}")
            if attr and name in self.typed:
                st.sinks.add(f"{how}:state:{self.qualify(self.typed[name])}.{attr}{item}")
        elif name in self.globals:
            st.sinks.add(f"{how}:{self.globals[name]}")

    # ── expressions ─────────────────────────────────────
    def _scan(self, st: _Stmt, expr: ast.AST) -> None:
        called: set[int] = set()
        items: dict[int, str] = {}  # id of `x.field` read only through one literal key
        stored: set[int] = set()  # id of `x.field` that only has an entry assigned
        for n in ast.walk(expr):
            if isinstance(n, ast.Subscript) and not isinstance(n.ctx, ast.Load):
                stored.add(id(n.value))
            if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load) and _literal(n.slice):
                items[id(n.value)] = f"[{_literal(n.slice)}]"
            elif (
                isinstance(n, ast.Call)
                and n.args
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "get"
                and (key := _literal(n.args[0]))
            ):
                items[id(n.func.value)] = f"[{key}]"
            if isinstance(n, ast.Call):
                st.calls.append(n)
                called.add(id(n.func))
                self._call(st, n)
            elif isinstance(n, ast.Name):
                (st.uses if isinstance(n.ctx, ast.Load) else st.defs).add(n.id)
                if isinstance(n.ctx, ast.Load) and n.id in self.globals:
                    st.reads.add(self.globals[n.id])
            elif isinstance(n, (ast.Yield, ast.YieldFrom)):
                st.sinks.add("return")
            elif isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load):
                if _dotted(n.value) == "os.environ":
                    st.reads.add(f"config:{_pattern(n.slice) or '*'}")
            elif (
                isinstance(n, ast.Attribute)
                and isinstance(n.ctx, ast.Load)
                and id(n) not in called
                and id(n) not in stored
                and (isinstance(n.value, ast.Name) or self._row(n.value))
            ):
                if not isinstance(n.value, ast.Name):
                    if n.attr != "objects":
                        st.reads.add(artifact_key("table", f"{self._row(n.value)}.{n.attr}"))
                    continue
                name = n.value.id
                item = items.get(id(n), "")
                if name == "self":
                    st.reads.add(f"state:{self.qualify(self.class_name)}.{n.attr}{item}")
                elif name == "settings":
                    st.reads.add(f"config:{n.attr}")
                elif name in self.own:
                    continue  # a row this function made: nothing else wrote its columns
                elif (name in self.instances or self.is_model(name)) and n.attr != "objects":
                    model = self.instances.get(name, name)
                    st.reads.add(artifact_key("table", f"{model}.{n.attr}"))
                elif name in self.typed:
                    owner = self.qualify(self.typed[name])
                    st.reads |= {f"state:{owner}.{n.attr}{item}", f"type:{owner}.{n.attr}"}

    def _row(self, node: ast.expr) -> str:
        """The model of `Model.objects.get(..)` or `.first()`, "" for anything else."""
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            return ""
        if node.func.attr not in ("get", "first", "last"):
            return ""
        parts = _dotted(node.func).split(".")
        inner: ast.expr = node.func.value
        while (
            not parts[0] and isinstance(inner, ast.Call) and isinstance(inner.func, ast.Attribute)
        ):
            parts, inner = _dotted(inner.func).split("."), inner.func.value
        return next((p for p in parts if self.is_model(p)), "")

    def _narrow(self) -> None:
        """A function that reads named columns of a table is not a reader of all of them."""
        columns = {
            r.split(".")[0]
            for st in self.stmts
            for r in st.reads
            if r.startswith("table:") and "." in r
        }
        for st in self.stmts:
            st.reads -= columns

    def _call(self, st: _Stmt, call: ast.Call) -> None:
        func, args = call.func, call.args
        dotted = _dotted(func)
        last = func.attr if isinstance(func, ast.Attribute) else dotted
        first = _literal(args[0]) if args else None
        if last in ("getattr", "setattr") and dotted == last and len(args) > 1:
            self._reflect(st, args[0], _pattern(args[1]) or "*", last)
        elif last in ("execute", "executemany", "text", "raw") and args:
            self._sql(st, args[0])
        if dotted in ("os.getenv", "os.environ.get"):
            st.reads.add(f"config:{(args and _pattern(args[0])) or '*'}")
        elif dotted in ("os.environ.pop", "os.environ.setdefault", "os.environ.update"):
            st.sinks.add(f"write:config:{(args and _pattern(args[0])) or '*'}")
        elif dotted == "open" and args and (pattern := _pattern(args[0])):
            mode = _literal(args[1]) if len(args) > 1 else None
            mode = mode or next((_literal(k.value) for k in call.keywords if k.arg == "mode"), "r")
            key = artifact_key("file", pattern)
            if set(mode or "r") & set("wax+"):
                st.sinks.add(f"write:{key}")
            else:
                st.reads.add(key)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Call):
            path = func.value
            pattern = _pattern(path.args[0]) if path.args else None
            if _dotted(path.func).endswith("Path") and pattern:
                if last.startswith("write"):
                    st.sinks.add(f"write:{artifact_key('file', pattern)}")
                elif last.startswith("read"):
                    st.reads.add(artifact_key("file", pattern))
        self._message(st, call, dotted, last, first)
        if last in _QUERY_FUNCS and args and self.is_model(_dotted(args[0])):
            key = artifact_key("table", _dotted(args[0]))
            if _QUERY_FUNCS[last] == "writes":
                st.sinks.add(f"write:{key}")
            else:
                st.reads.add(key)
        queried = _root(func.value)[0] if isinstance(func, ast.Attribute) else ""
        if last in ("filter", "exclude", "get") and self.is_model(queried):
            for k in call.keywords:
                if k.arg:
                    column = k.arg.split("__")[0]
                    st.reads.add(artifact_key("table", f"{queried}.{column}"))
        added = args[0].id if args and isinstance(args[0], ast.Name) else ""
        if last in ("add", "delete", "merge") and added in self.instances:
            st.sinks.add(f"write:{artifact_key('table', self.instances[added])}")
        if not isinstance(func, ast.Attribute):
            return
        name, attr = _root(func.value)
        if name in self.instances or self.is_model(name):
            key = artifact_key("table", self.instances.get(name, name))
            if last in _ORM_WRITES:
                st.sinks.add(f"write:{key}")
            elif attr == "objects":
                st.reads.add(key)
        elif last in _HTTP and _dotted(func.value).rsplit(".", 1)[-1] in _HTTP_CLIENTS:
            return  # a request, not a change of the client
        elif last in _MUTATORS and name not in self.locals and not _writes_nothing(call):
            self._touch(st, name, attr, "write")

    def _reflect(self, st: _Stmt, owner: ast.expr, attr: str, how: str) -> None:
        """`getattr`/`setattr` on `self` or a typed parameter."""
        name = _dotted(owner)
        cls = self.class_name if name == "self" else self.typed.get(name, "")
        if not cls:
            return
        key = f"state:{self.qualify(cls)}.{attr}"
        if how == "setattr":
            st.sinks.add(f"write:{key}")
        else:
            st.reads.add(key)

    def _sql(self, st: _Stmt, query: ast.expr) -> None:
        """Tables of a literal statement; `table:*` when the text is built at run time."""
        text = _literal(query)
        if text is None:
            built = _pattern(query)
            if isinstance(query, ast.BinOp):
                built = next((t for n in ast.walk(query) if (t := _literal(n))), "")
            if built and _SQL.match(built):
                st.reads.add("table:*")
            return
        if not _SQL.match(text):
            return
        for verb, table in _SQL_TABLE.findall(text):
            key = artifact_key("table", table)
            write = verb.upper() in ("INTO", "UPDATE") or (
                text.lstrip()[:6].upper() == "DELETE" and verb.upper() == "FROM"
            )
            if write:
                st.sinks.add(f"write:{key}")
            else:
                st.reads.add(key)

    def _message(
        self, st: _Stmt, call: ast.Call, dotted: str, last: str, first: str | None
    ) -> None:
        """Events, queue topics and HTTP requests."""
        func = call.func
        if not isinstance(func, ast.Attribute):
            return
        if first and last in _EMIT:
            st.sinks.add(f"write:{artifact_key(_EMIT[last], first)}")
        elif first and last in _LISTEN:
            st.reads.add(artifact_key(_LISTEN[last], first))
        elif last in ("send", "send_robust") and any(k.arg == "sender" for k in call.keywords):
            signal = _dotted(func.value).rsplit(".", 1)[-1]
            st.sinks.add(f"write:{artifact_key('event', signal)}")
        elif last == "connect" and call.args and _dotted(call.args[0]):
            st.reads.add(artifact_key("event", _dotted(func.value).rsplit(".", 1)[-1]))
        elif last in _HTTP and _dotted(func.value).rsplit(".", 1)[-1] in _HTTP_CLIENTS:
            url = _pattern(call.args[0]) if call.args else None
            if url and "/" in url:
                st.reads.add(artifact_key("route", url.replace("*", "{}"), last))

    # ── slices ──────────────────────────────────────────
    def backward(self, seeds: Iterable[int]) -> list[int]:
        """Statements the seeds depend on, by data and by control, in source order."""
        defined: dict[str, list[int]] = {}
        for i, st in enumerate(self.stmts):
            for name in st.defs:
                defined.setdefault(name, []).append(i)
        out = set(seeds)
        todo = list(out)
        while todo:
            st = self.stmts[todo.pop()]
            for i in (*st.ctrl, *(j for name in st.uses for j in defined.get(name, ()))):
                if i not in out:
                    out.add(i)
                    todo.append(i)
        return sorted(out)

    def forward(self, seeds: Iterable[int], names: Iterable[str] = ()) -> list[int]:
        """The seeds and every statement that depends on them or on `names`."""
        out = set(seeds)
        live = set(names)
        for i in out:
            live |= self.stmts[i].defs
        grew = True
        while grew:
            grew = False
            for i, st in enumerate(self.stmts):
                if i not in out and (st.uses & live or out.intersection(st.ctrl)):
                    out.add(i)
                    live |= st.defs
                    grew = True
        return sorted(out)

    def outputs(self, affected: Iterable[int]) -> set[str]:
        """Channels through which what happens in `affected` leaves the function."""
        out: set[str] = set()
        for i in affected:
            st = self.stmts[i]
            for sink in st.sinks:
                if sink == "raise":
                    out |= {
                        f"raise:{n}" for n in st.raised if not _caught(n, st.handled, self.bases)
                    }
                else:
                    out.add(sink)
        return out

    def _dump(self, order: list[int]) -> str:
        """Canonical text of a slice: locals are numbered by first appearance."""
        seen: dict[str, str] = {}
        renamed: list[tuple[Any, str, str]] = []
        parts = []
        for i in order:
            st = self.stmts[i]
            for expr in st.exprs:
                for n in ast.walk(expr):
                    attr = "id" if isinstance(n, ast.Name) else "name"
                    old = getattr(n, attr, None)
                    if isinstance(old, str) and old in self.locals:
                        renamed.append((n, attr, old))
                        setattr(n, attr, seen.setdefault(old, f"_{len(seen)}"))
            parts.append(f"{st.kind}{len(st.ctrl)}{st.arm}:" + ",".join(map(ast.dump, st.exprs)))
        for n, attr, old in renamed:
            setattr(n, attr, old)
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]

    def summary(self) -> Summary:
        """The effect summary of this function."""
        a = self.node.args
        positional = [p.arg for p in (*a.posonlyargs, *a.args)]
        defaults = len(a.defaults)
        required = positional[: len(positional) - defaults] + [
            p.arg for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True) if d is None
        ]
        note = ast.dump(self.node.returns) if self.node.returns else ""
        sinks: dict[str, list[int]] = {}
        for i, st in enumerate(self.stmts):
            for sink in st.sinks:
                sinks.setdefault(sink, []).append(i)
        returned = self.backward(sinks.get("return", ()))
        raised = {c[6:] for c in self.outputs(range(len(self.stmts))) if c.startswith("raise:")}
        reads = {r for st in self.stmts for r in st.reads} | self.listens
        writes = {s[6:] for s in sinks if s.startswith("write:")}
        hints = [_dotted(self.node.returns)] if self.node.returns else []
        hints += [_dotted(c.func) for i in returned for c in self.stmts[i].calls]
        returns_types = {
            artifact_key("type", self.qualify(h.rsplit(".", 1)[-1]))
            for h in hints
            if h.rsplit(".", 1)[-1] in self.bases
        }
        produces = writes | returns_types
        produces |= {f"exc:{self.qualify(e)}" for e in raised}
        consumes = reads | {f"type:{self.qualify(t)}" for t in self.typed.values()}
        consumes |= {f"exc:{self.qualify(e)}" for e in self.catches}
        return Summary(
            signature="|".join(
                (type(self.node).__name__, ast.dump(a), ",".join(sorted(self.decorators)))
            ),
            positional=tuple(positional),
            keyword_only=tuple(p.arg for p in a.kwonlyargs),
            required=tuple(required),
            variadic=(a.vararg is not None, a.kwarg is not None),
            return_annotation=note,
            return_deps=tuple(
                sorted({u for i in returned for u in self.stmts[i].uses} & set(self.params))
            ),
            mutates=tuple(sorted(s[7:] for s in sinks if s.startswith("mutate:"))),
            reads=tuple(sorted(reads)),
            writes=tuple(sorted(writes)),
            raises=tuple(sorted(raised)),
            catches=tuple(sorted(self.catches)),
            produces=tuple(sorted(produces)),
            consumes=tuple(sorted(consumes)),
            shapes={s: self._dump(self.backward(at)) for s, at in sorted(sinks.items())},
        )


def classify_change(function_id: str, old: Summary, new: Summary | None) -> Change:
    """Which contracts differ between two summaries of a function (`new=None`: removed)."""
    if new is None:
        return Change(function_id, ("signature",), ("signature",), compatible=False)
    kinds: list[str] = []
    channels: set[str] = set()
    compatible = True
    if old.signature != new.signature:
        kinds.append("signature")
        channels.add("signature")
        compatible = (
            new.positional[: len(old.positional)] == old.positional
            and set(old.keyword_only) <= set(new.keyword_only) | set(new.positional)
            and set(new.required) <= set(old.required)
            and old.variadic <= new.variadic
        )
    moved = {k for k in old.shapes.keys() | new.shapes if old.shapes.get(k) != new.shapes.get(k)}
    if "return" in moved or old.return_annotation != new.return_annotation:
        kinds.append("return contract")
        channels.add("return")
    effects = {k for k in moved if k == "effect" or k.startswith(("write:", "mutate:"))}
    if effects:
        kinds.append("side effect")
        channels |= effects
    differing = set(old.raises) ^ set(new.raises) | (set(old.catches) ^ set(new.catches))
    if "raise" in moved or differing:
        kinds.append("exception contract")
        differing = differing or set(old.raises) | set(new.raises)
        channels |= {f"raise:{e}" for e in differing}
    return Change(
        function_id, tuple(kinds or ["internal-only"]), tuple(sorted(channels)), compatible
    )


def _mounts(source: str, calls: tuple[str, ...]) -> list[tuple[str, str, str]]:
    """(router, prefix, what it is mounted on) of `x = APIRouter(prefix=...)` or
    `app.include_router(x, ...)`."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return []
    assigned = {
        id(s.value): s.targets[0].id
        for s in ast.walk(tree)
        if isinstance(s, ast.Assign) and isinstance(s.targets[0], ast.Name)
    }
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or _dotted(n.func).rsplit(".", 1)[-1] not in calls:
            continue
        prefix = next(
            (
                p
                for k in n.keywords
                if k.arg in ("prefix", "url_prefix")
                if (p := _literal(k.value))
            ),
            "",
        )
        name = assigned.get(id(n)) or (_dotted(n.args[0]) if n.args else "")
        if prefix and name:
            parent = _dotted(n.func.value) if isinstance(n.func, ast.Attribute) else ""
            out.append((name, prefix, parent))
    return out


def _parse(source: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            body = ast.parse(source).body
    except (SyntaxError, ValueError, RecursionError):
        return None
    return body[0] if body and isinstance(body[0], _Def) else None


class Program:
    """The Python functions of one tree. Bodies are built only when asked for."""

    def __init__(
        self,
        functions: Sequence[ParsedFunction],
        modules: Mapping[str, str] | None = None,
        root: str = "",
        is_test: Callable[[str], bool] = lambda path: False,  # of a root-relative path
    ) -> None:
        self.functions = {f.id: f for f in functions if f.language == "python"}
        self.modules = modules or {}  # file path -> source, for module globals
        self.root = root
        self.tests = {
            path
            for path in {f.file_path for f in self.functions.values()}
            if is_test(path.removeprefix(root).strip("/"))
        }
        self._defined = {(f.file_path, f.qualified_name) for f in self.functions.values()}
        self.bases: dict[str, list[str]] = {}
        self.homes: dict[str, dict[str, str]] = {}  # class name -> file -> module
        for f in self.functions.values():
            for cls, bases in f.bare_classes.items():
                self.bases.setdefault(cls, list(bases))
                self.homes.setdefault(cls, {})[f.file_path] = self.module_name(f.file_path)
            if f.class_name:
                self.bases[f.class_name] = list(f.class_bases)
                self.homes.setdefault(f.class_name, {})[f.file_path] = self.module_name(f.file_path)
        self._bodies: dict[str, Body | None] = {}
        self._globals: dict[str, frozenset[str]] = {}
        self._stems: dict[str, list[str]] | None = None  # module stem -> files
        self._summaries: dict[str, Summary] = {}  # by content hash
        self.store = FactStore()  # the artifact facts of every function summarised so far
        self._stated: set[str] = set()
        self._consumers: dict[str, dict[str, list[int]]] = {}
        self._mounts: dict[str, str] | None = None
        self._prefixes: dict[str, dict[str, str]] = {}

    def module_name(self, path: str) -> str:
        """Dotted module of a file, relative to the root and any `src/`."""
        rel = path.removeprefix(self.root).strip("/").removeprefix("src/")
        return rel.removesuffix(".py").removesuffix("/__init__").replace("/", ".")

    def module_globals(self, path: str) -> frozenset[str]:
        """Names assigned at the top level of a file."""
        if path not in self._globals:
            try:
                body = ast.parse(self.modules.get(path, "")).body
            except (SyntaxError, ValueError, RecursionError):
                body = []
            self._globals[path] = frozenset(
                t.id
                for s in body
                if isinstance(s, (ast.Assign, ast.AnnAssign))
                for t in (s.targets if isinstance(s, ast.Assign) else [s.target])
                if isinstance(t, ast.Name)
            )
        return self._globals[path]

    def prefixes(self, path: str) -> dict[str, str]:
        """Router or blueprint variable of a file -> its base path: where it is mounted
        (`include_router`, `register_blueprint`, anywhere) plus its own prefix."""
        if path in self._prefixes:
            return self._prefixes[path]
        if self._mounts is None:
            mounted: dict[str, tuple[str, str]] = {}  # router -> (what mounts it, prefix)
            for source in self.modules.values():
                if "include_router" not in source and "register_blueprint" not in source:
                    continue
                for name, prefix, parent in _mounts(
                    source, ("include_router", "register_blueprint")
                ):
                    mounted[name.rsplit(".", 1)[-1]] = (parent.rsplit(".", 1)[-1], prefix)
            self._mounts = {}
            for name in mounted:
                full, at, seen = "", name, set()
                while at in mounted and at not in seen:
                    seen.add(at)
                    at, prefix = mounted[at]
                    full = prefix.rstrip("/") + full
                self._mounts[name] = full
        source = self.modules.get(path, "")
        own = {
            name: prefix
            for name, prefix, _ in (
                _mounts(source, ("APIRouter", "Blueprint")) if "prefix" in source else []
            )
        }
        self._prefixes[path] = {
            name: self._mounts.get(name, "").rstrip("/") + own.get(name, "")
            for name in {*own, *self._mounts}
        }
        return self._prefixes[path]

    def global_keys(self, f: ParsedFunction) -> dict[str, str]:
        """Local name -> artifact key of each module global `f` can name."""
        module = self.module_name(f.file_path)
        keys = {n: artifact_key("state", f"{module}.{n}") for n in self.module_globals(f.file_path)}
        if self._stems is None:
            self._stems = {}
            for path in self.modules:
                self._stems.setdefault(self.module_name(path).rsplit(".", 1)[-1], []).append(path)
        for local, target in f.imports.items():
            parts = target.lstrip(".").split(".")
            for path in self._stems.get(parts[-2], ()) if len(parts) > 1 else ():
                if parts[-1] in self.module_globals(path):
                    home = self.module_name(path)
                    keys[local] = artifact_key("state", f"{home}.{parts[-1]}")
        return keys

    def qualify(self, f: ParsedFunction, name: str) -> str:
        """`mod.Cls` for a class name written in `f`, naming the module that defines it."""
        homes = self.homes.get(name, {})
        if f.file_path in homes:
            return f"{homes[f.file_path]}.{name}"
        if name == f.class_name:  # two local classes may share a simple name
            parts = f.qualified_name.split(".")[:-1]
            if name in parts:
                last = len(parts) - parts[::-1].index(name)
                return f"{self.module_name(f.file_path)}.{'.'.join(parts[:last])}"
        written = f.imports.get(name, "").lstrip(".").rsplit(".", 1)[0]
        for module in homes.values():
            if written and f".{module}".endswith(f".{written}"):
                return f"{module}.{name}"
        return f"{next(iter(homes.values()))}.{name}" if homes else name

    def body(self, function_id: str) -> Body | None:
        """The statement layer of a function; None if it does not parse."""
        if function_id not in self._bodies:
            f = self.functions.get(function_id)
            node = _parse(f.source_text) if f else None
            self._bodies[function_id] = (
                None
                if f is None or node is None
                else Body(
                    node,
                    f.class_name,
                    self.module_name(f.file_path),
                    self.global_keys(f),
                    lambda name, f=f: self.qualify(f, name),  # type: ignore[misc]
                    self.bases,
                    f.decorators,
                    self.prefixes(f.file_path),
                )
            )
        return self._bodies[function_id]

    def related(self, a: str, b: str) -> bool:
        """Whether two classes (`mod.Cls` or bare) are one hierarchy line."""
        full, other = a, b
        a, b = a.rsplit(".", 1)[-1], b.rsplit(".", 1)[-1]
        if a == b:
            return full in (other, a) or other == b
        return a in ancestors(b, self.bases) or b in ancestors(a, self.bases)

    def matching(self, consumed: str, produced: Iterable[str]) -> list[str]:
        """The keys of `produced` whose change a consumer of `consumed` sees."""
        return [p for p in produced if _matches(p, consumed, self.related)]

    def visible(self, key: str, producer: str, consumer: str) -> bool:
        """Whether `consumer` can see what `producer` produced under `key`.

        What a test sets up stays in its file, and what a test case itself produces stays in
        it. Objects and apps defined inside a function stay inside it. The path "/" does not
        identify an application, so it only links within one file.
        """
        p, c = self.functions[producer], self.functions[consumer]
        same_file = p.file_path == c.file_path
        if p.file_path in self.tests and (not same_file or p.function_name.startswith("test")):
            return False
        if key.startswith("route:") and not same_file:
            source = self.modules.get(p.file_path, "")
            if _STANDALONE.search(source):  # its own app: serves what lives beside or imports it
                home = posixpath.dirname(p.file_path)
                module = self.module_name(p.file_path).rsplit(".", 1)[-1]
                imported = any(module in t.split(".") for t in c.imports.values())
                if not (c.file_path.startswith(f"{home}/") or imported):
                    return False
        if not key.startswith(("state:", "route:", "event:")):
            return True
        if key.startswith("route:") and key.endswith(" /") and not same_file:
            return False
        parts = p.qualified_name.split(".")
        for end in range(1, len(parts)):
            outer = ".".join(parts[:end])
            if (p.file_path, outer) in self._defined:  # local to an enclosing function
                inner = c.qualified_name == outer or c.qualified_name.startswith(f"{outer}.")
                return same_file and inner
        if key.startswith("route:"):  # a consumer that serves the path itself talks to itself
            served = key.removeprefix("route:")
            if any(
                served in {r.removeprefix("route:") for d in f.decorators for r in _routes(d)}
                for f in self.functions.values()
                if f.file_path == c.file_path
                and f.qualified_name.startswith(f"{c.qualified_name}.")
            ):
                return False
        return True

    def consumers(self, key: str) -> dict[str, list[int]]:
        """Functions consuming an artifact -> the statements that do. Only functions that
        mention the artifact are analysed, and the answer is kept."""
        if key not in self._consumers:
            self._consumers[key] = self._find_consumers(key)
        return self._consumers[key]

    def _find_consumers(self, key: str) -> dict[str, list[int]]:
        kind, _, name = key.partition(":")
        if kind == "route":
            words = [w for w in name.split(" ", 1)[-1].split("/") if w and w != "{}"]
        else:
            words = [_item(name)[0].split(".")[-1 if kind in ("state", "type", "exc") else 0]]
        words = [w for w in words if "*" not in w]
        out: dict[str, list[int]] = {}
        for fid, f in self.functions.items():
            text = "\n".join((*f.decorators, f.source_text)).lower()
            if not all(w.lower() in text for w in words):
                continue
            self.summary(fid)
            body = self.body(fid)
            if body is None:
                continue
            if not any(
                f.kind in CONSUMED and _matches(key, f.object, self.related)
                for f in self.store.outgoing(fid)
            ):
                continue
            hits = [
                i
                for i, st in enumerate(body.stmts)
                if any(_matches(key, r, self.related) for r in st.reads)
            ]
            out[fid] = hits or list(range(len(body.stmts)))
        return out

    def dynamic_keys(self) -> dict[str, int]:
        """Run-time keys in what has been summarised: how much the walk cannot see."""
        out: dict[str, int] = {}
        for s in self._summaries.values():
            for key in {*s.produces, *s.consumes}:
                if dynamic(key):
                    kind = key.split(":", 1)[0]
                    out[kind] = out.get(kind, 0) + 1
        return out

    def summary(self, function_id: str) -> Summary | None:
        """The effect summary, cached by the function's content."""
        f = self.functions.get(function_id)
        if f is None:
            return None
        key = hashlib.sha256(
            "\0".join((f.file_path, f.class_name, *f.decorators, f.source_text)).encode()
        ).hexdigest()
        if key not in self._summaries:
            body = self.body(function_id)
            if body is None:
                return None
            self._summaries[key] = body.summary()
        if function_id not in self._stated:
            self._stated.add(function_id)
            self.store.add(_facts(function_id, f.file_path, self._summaries[key]))
        return self._summaries[key]


def _facts(function_id: str, file: str, summary: Summary) -> Iterator[Fact]:
    """A summary's artifacts as facts: function `subject` -> artifact key `object`.

    reads/writes for stored state, raises/catches for exceptions, produces/consumes for the
    rest; a key built at run time has confidence "guess".
    """
    version = EffectsProvider.version()
    for keys, (stored, raised, other) in (
        (summary.produces, PRODUCED),
        (summary.consumes, CONSUMED),
    ):
        for key in keys:
            kind = key.split(":", 1)[0]
            yield Fact(
                stored if kind in _STATEFUL else raised if kind == "exc" else other,
                function_id,
                key,
                EffectsProvider.name,
                version,
                confidence="guess" if dynamic(key) else "exact",
                file=file,
            )


class EffectsProvider:
    """`reads`, `writes`, `raises`, `catches`, `produces` and `consumes` facts of every Python
    function. Not a built-in provider: it parses every body, so it runs only when asked for."""

    name = "effects"
    tier = "bare"

    def __init__(
        self,
        modules: Mapping[str, str] | None = None,
        root: str = "",
        is_test: Callable[[str], bool] = lambda path: False,
    ) -> None:
        self.modules, self.root, self.is_test = modules, root, is_test

    @staticmethod
    @functools.cache
    def version() -> str:
        """Hash of the sources that decide what this provider states."""
        h = hashlib.sha256()
        for name in ("effects.py", "taint.py", "type_flow.py"):
            h.update(Path(__file__).with_name(name).read_bytes())
        return h.hexdigest()[:16]

    def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]:
        """The artifact facts of `functions`."""
        program = Program(functions, self.modules, self.root, self.is_test)
        for fid in program.functions:
            program.summary(fid)
        for kind in (*PRODUCED, *CONSUMED):
            yield from program.store.by_kind(kind)


async def summarise_async(program: Program, function_ids: Sequence[str]) -> list[Summary | None]:
    """`Program.summary` of several functions, off the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: [program.summary(i) for i in function_ids])


def changes_between(old: Program, new: Program) -> list[Change]:
    """A `Change` for every function of `old` whose text differs or is gone in `new`."""
    out = []
    for fid, f in old.functions.items():
        now = new.functions.get(fid)
        if now is not None and (now.source_text, now.decorators) == (f.source_text, f.decorators):
            continue
        before = old.summary(fid)
        after = new.summary(fid) if now is not None else None
        if before is not None and (now is None or after is not None):
            out.append(classify_change(fid, before, after))
    return out


# ── impact ──────────────────────────────────────────────
class _Walk:
    def __init__(
        self, graph: IntentGraph, program: Program, width: int, capped: dict[str, int]
    ) -> None:
        self.graph, self.program = graph, program
        self.width, self.capped = width, capped
        self.found: dict[str, Impact] = {}
        self.queued: set[tuple[str, str]] = set()
        self.todo: deque[tuple[str, str]] = deque()

    def is_test(self, fid: str) -> bool:
        node = self.graph.nodes.get(fid)
        return bool(node and node.features.get("test") and node.label.startswith("test"))

    def label(self, fid: str) -> str:
        node = self.graph.nodes.get(fid)
        return node.label if node else fid

    def add(self, fid: str, channel: str, reason: str) -> None:
        self.found.setdefault(fid, Impact(fid, channel, reason))

    def push(self, fid: str, channel: str) -> None:
        if (fid, channel) not in self.queued:
            self.queued.add((fid, channel))
            self.todo.append((fid, channel))

    def sites(self, caller: str, callee: str) -> list[tuple[int, ast.Call | None]]:
        """(statement, call) of the places `caller` uses `callee`; call None: attribute access."""
        body, f = self.program.body(caller), self.program.functions.get(callee)
        if body is None or f is None:
            return []
        name = f.class_name if f.function_name in ("__init__", "__new__") else f.function_name
        names = {name, f.function_name}
        imports = self.program.functions[caller].imports
        names |= {k for k, v in imports.items() if v.rsplit(".", 1)[-1] == name}
        prop = any(d.lstrip("@").endswith("property") for d in f.decorators)
        out: list[tuple[int, ast.Call | None]] = []
        for i, st in enumerate(body.stmts):
            for call in st.calls:
                if _dotted(call.func).rsplit(".", 1)[-1] in names or (
                    isinstance(call.func, ast.Attribute) and call.func.attr in names
                ):
                    out.append((i, call))
            if prop and any(
                isinstance(n, ast.Attribute) and n.attr == name
                for e in st.exprs
                for n in ast.walk(e)
            ):
                out.append((i, None))
        return out

    def onward(self, fid: str, channels: Iterable[str]) -> None:
        for channel in sorted(channels):
            self.push(fid, channel)

    def run(self, source: str, channel: str, compatible: bool) -> None:
        kind, _, detail = channel.partition(":")
        if kind == "write":
            self.readers(source, detail)
            return
        what = self.label(source)
        for c in self.graph.callers(source):
            body = self.program.body(c)
            if body is None:
                continue
            sites = self.sites(c, source)
            if kind == "signature":
                self.add(c, "signature", f"calls {what}, whose signature changed")
                if not compatible:
                    self.push(c, "raise:TypeError")
            elif not sites:  # passed around, called by an operator or `with`: assume anything
                self.add(c, kind, f"depends on {what} without a visible call")
                self.onward(c, {"return": ("return", "effect")}.get(kind, (channel,)))
            elif kind == "return":
                used = [i for i, call in sites if call is None or body.stmts[i].ignored is not call]
                if used:
                    self.add(c, kind, f"uses the result of {what}")
                    self.onward(c, body.outputs(body.forward(used)))
            elif kind == "effect":
                self.add(c, kind, f"runs {what}, whose side effects changed")
                self.push(c, channel)
            elif kind == "mutate":
                self.mutation(c, source, body, sites, detail)
            elif kind == "raise":
                self.exception(c, source, body, sites, detail)

    def mutation(
        self,
        caller: str,
        callee: str,
        body: Body,
        sites: list[tuple[int, ast.Call | None]],
        param: str,
    ) -> None:
        summary = self.program.summary(callee)
        if summary is None:
            return
        f = self.program.functions[callee]
        positional = list(summary.positional)
        if f.class_name and positional[:1] in (["self"], ["cls"]):
            positional = positional[1:]
        for i, call in sites:
            if call is None:
                continue
            arg = next((k.value for k in call.keywords if k.arg == param), None)
            if arg is None and param in positional and positional.index(param) < len(call.args):
                arg = call.args[positional.index(param)]
            if arg is None:
                continue
            name, attr = _root(arg)
            after = [
                j
                for j, st in enumerate(body.stmts)
                if j > i and (name in st.uses) and name != "self"
            ]
            escapes: set[str] = set()
            if name == "self" and attr:
                escapes.add(f"write:state:{body.qualify(body.class_name)}.{attr}")
            elif name in body.params:
                escapes.add(f"mutate:{name}")
            if after or escapes:
                why = f"uses the argument {self.label(callee)} mutates"
                self.add(caller, "mutate", why)
                self.onward(caller, escapes | body.outputs(body.forward(after)))

    def exception(
        self,
        caller: str,
        callee: str,
        body: Body,
        sites: list[tuple[int, ast.Call | None]],
        exc: str,
    ) -> None:
        bases = self.program.bases
        for i, _call in sites:
            handled = body.stmts[i].handled
            if _caught(exc, handled, bases):
                self.add(caller, "raise", f"catches {exc} around {self.label(callee)}")
                handlers = [
                    j
                    for j, st in enumerate(body.stmts)
                    if st.kind == "Except" and _caught(exc, st.raised, bases)
                ]
                self.onward(caller, body.outputs(body.forward(handlers)))
            else:  # passes through; the test runner is the handler of last resort
                if self.is_test(caller):
                    self.add(caller, "raise", f"{exc} from {self.label(callee)} is not caught")
                self.push(caller, f"raise:{exc}")

    def readers(self, writer: str, key: str) -> None:
        """Every function that consumes the artifact `writer` produces, nearest first, at
        most `width` of them: a key everything reads says little about any one reader."""
        if dynamic(key):
            return
        found = {
            fid: hits
            for fid, hits in self.program.consumers(key).items()
            if fid != writer and self.program.visible(key, writer, fid)
        }
        source = self.program.functions[writer]

        def nearness(fid: str) -> tuple[bool, bool, str]:
            f = self.program.functions[fid]
            return (f.file_path != source.file_path, f.class_name != source.class_name, fid)

        note = ""
        if len(found) > self.width:
            self.capped[key] = len(found) - self.width
            note = f" (1 of {len(found)} consumers; {self.capped[key]} not walked)"
        for fid in sorted(found, key=nearness)[: self.width]:
            body, hits = self.program.body(fid), found[fid]
            if body is None:
                continue
            self.add(fid, "write", f"consumes {key}, produced by {self.label(writer)}{note}")
            self.onward(fid, body.outputs(body.forward(hits)))
        if not key.startswith("state:"):
            return
        # a caller reading the field of the object it had the writer change
        attr = _item(key)[0].rsplit(".", 1)[-1]
        for c in self.graph.callers(writer):
            body = self.program.body(c)
            if body is None:
                continue
            hits = [
                i
                for i, st in enumerate(body.stmts)
                if any(
                    isinstance(n, ast.Attribute) and n.attr == attr and isinstance(n.ctx, ast.Load)
                    for e in st.exprs
                    for n in ast.walk(e)
                )
            ]
            if hits:
                self.add(c, "write", f"reads .{attr}, written by {self.label(writer)}")
                self.onward(c, body.outputs(body.forward(hits)))


def impact(
    graph: IntentGraph,
    program: Program,
    changes: Sequence[Change],
    width: int = WIDTH,
    capped: dict[str, int] | None = None,
) -> list[Impact]:
    """Functions affected by `changes`, following only the channels that changed.

    `graph` and `program` describe the tree before the change. `capped` receives, per artifact
    with more than `width` consumers, how many were not walked.
    """
    walk = _Walk(graph, program, width, {} if capped is None else capped)
    compatible = {c.function_id: c.compatible for c in changes}
    for change in changes:
        for c in graph.callers(change.function_id):
            if walk.is_test(c):
                walk.add(c, "tests", f"tests {walk.label(change.function_id)}")
        walk.onward(change.function_id, change.channels)
    while walk.todo:
        fid, channel = walk.todo.popleft()
        walk.run(fid, channel, compatible.get(fid, False))
    return [i for i in walk.found.values() if i.function_id not in compatible]
