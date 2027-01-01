"""JS/TS value flow: which project functions each call of each unit can run.

A field-sensitive, flow-insensitive points-to analysis (Andersen) over every JS/TS module of the
project: functions, classes, object literals, prototypes and `module.exports` are objects;
variables, parameters, returns, `this` and properties are sets of them. Classes and their
instances share the prototype object. Library code is not analysed: its values are unknown."""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from axiom.services.ast_service import ParsedFunction
from axiom.services.js_modules import Resolver

logger = logging.getLogger(__name__)

LANGUAGES = ("javascript", "typescript")
_MAX_BYTES = 400_000  # bigger files are bundles, not sources
_MAX_OBJECTS = 16  # a set this large proves nothing: stop it from spreading
_FUNCS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "method_definition",
        "function_expression",
        "function",
        "generator_function",
        "arrow_function",
    }
)
_CLASSES = frozenset({"class_declaration", "class", "abstract_class_declaration"})
# calls that copy the second argument's members onto the first
_MIXINS = frozenset({"mixin", "assign", "merge", "extend", "setPrototypeOf", "inherits", "_extend"})
# members of built-in values: on an unknown receiver their name says nothing
_BUILTIN = frozenset("""
    then catch finally map filter forEach reduce some every find findIndex includes indexOf
    push pop shift unshift slice splice join concat sort reverse keys values entries get set
    has add delete clear toString valueOf call apply bind exec test match replace split trim
    on once off emit addEventListener removeEventListener write end read pipe close open
    next resolve reject all race parse stringify json text blob clone append remove toJSON
    log error warn info debug abort cancel start stop send status type name code message
    stack
    """.split())  # noqa: SIM905


_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
_ASIDE = re.compile(
    r"(^|[/\\])(tests?|__tests__|spec|examples?|bench\w*|fixtures?)[/\\]|\.(test|spec)\."
)


@cache
def _language(suffix: str) -> Language:
    if suffix in (".ts", ".mts", ".cts"):
        return Language(tree_sitter_typescript.language_typescript())
    if suffix == ".tsx":
        return Language(tree_sitter_typescript.language_tsx())
    return Language(tree_sitter_javascript.language())


@dataclass(eq=False)
class Obj:
    """One abstract value: where it was written, and what it can do."""

    unit: int | None = None  # graph unit it runs when called
    params: list[int] = field(default_factory=list)  # variable nodes
    rest: int | None = None
    ret: int | None = None
    this: int | None = None  # None for arrows and non-functions
    proto: Obj | None = None  # of a class or constructor function: its instances
    fields: dict[str, int] = field(default_factory=dict)
    inherits: list[Obj] = field(default_factory=list)
    # property -> nodes loading it (an ordered set)
    readers: dict[str, dict[int, None]] = field(default_factory=dict)
    is_class: bool = False
    text: str | None = None  # a string constant: a property name known in full
    key_lists: list[int] = field(default_factory=list)  # nodes holding `Object.keys` of this
    base: int | None = None  # the class it extends


@dataclass(eq=False)
class Call:
    """A call site: `callee(args)` inside `unit`."""

    unit: int | None
    name: str
    args: list[int]
    result: int
    receiver: int | None = None
    new: bool = False
    done: set[int] = field(default_factory=set)


@dataclass(eq=False)
class Scope:
    unit: int | None
    names: dict[str, int] = field(default_factory=dict)
    outer: Scope | None = None
    this: int | None = None
    ret: int | None = None
    home: Obj | None = None  # the parent prototype, for `super`
    parent: int | None = None  # the parent class

    def find(self, name: str) -> int | None:
        at: Scope | None = self
        while at is not None:
            if name in at.names:
                return at.names[name]
            at = at.outer
        return None


class Solver:
    """Points-to sets and the constraints that fill them."""

    def __init__(self) -> None:
        # nodes are numbers, and most hold little: only what a node has is stored
        self.count = 0
        # ordered sets: what a full set keeps must not depend on memory addresses
        self.points: dict[int, dict[Obj, None]] = defaultdict(dict)
        self.edges: dict[int, set[int]] = defaultdict(set)
        self.loads: dict[int, list[tuple[str, int]]] = defaultdict(list)
        self.stores: dict[int, list[tuple[str, int]]] = defaultdict(list)
        self.calls: dict[int, list[Call]] = defaultdict(list)
        self.spreads: dict[int, list[tuple[int | None, int | None]]] = defaultdict(list)
        self.todo: list[tuple[int, Obj]] = []
        self.keyed: dict[int, list[tuple[str, int, int]]] = defaultdict(list)  # (op, base, other)
        self.keys_of: dict[int, list[int]] = defaultdict(list)  # nodes wanting its property names
        self.strings: dict[str, Obj] = {}
        self.targets: dict[int, dict[str, set[int]]] = {}  # unit -> name -> units run

    def node(self) -> int:
        self.count += 1
        return self.count - 1

    def of(self, obj: Obj) -> int:
        node = self.node()
        self.add(node, obj)
        return node

    def add(self, node: int, obj: Obj) -> None:
        found = self.points[node]
        if obj not in found and len(found) < _MAX_OBJECTS:
            found[obj] = None
            self.todo.append((node, obj))

    def flow(self, source: int, dest: int) -> None:
        if source != dest and dest not in self.edges[source]:
            self.edges[source].add(dest)
            for obj in list(self.points.get(source, ())):
                self.add(dest, obj)

    def member(self, obj: Obj, name: str) -> int:
        """The node of property `name` written on `obj` itself."""
        if (node := obj.fields.get(name)) is None:
            node = obj.fields[name] = self.node()
            # `o[key]` ("[]") may be any property
            for dest in (*obj.readers.get(name, ()), *obj.readers.get("[]", ())):
                self.flow(node, dest)
            if obj.key_lists and name != "[]":
                for dest in obj.key_lists:
                    self.add(dest, self.string(name))
        return node

    def read(self, obj: Obj, name: str, dest: int) -> None:
        """`dest` receives `obj.name`, own or inherited, now and later."""
        todo = [obj]
        while todo:
            at = todo.pop()
            readers = at.readers.setdefault(name, {})
            if dest in readers:  # this object and everything above it is already wired
                continue
            readers[dest] = None
            if name == "[]":
                for node in list(at.fields.values()):
                    self.flow(node, dest)
            elif name in at.fields:
                self.flow(at.fields[name], dest)
            todo += at.inherits

    def inherit(self, heir: Obj, parent: Obj) -> None:
        if heir is parent or parent in heir.inherits:
            return
        heir.inherits.append(parent)
        for name, readers in list(heir.readers.items()):
            for dest in list(readers):
                self.read(parent, name, dest)

    def string(self, text: str) -> Obj:
        if (obj := self.strings.get(text)) is None:
            obj = self.strings[text] = Obj(text=text)
        return obj

    def by_key(self, key: int, op: str, base: int, other: int) -> None:
        """`base[key]` loaded into or stored from `other`, for each constant `key` can be."""
        self.keyed[key].append((op, base, other))
        for obj in list(self.points.get(key, ())):
            if obj.text is not None:
                (
                    self.load(base, obj.text, other)
                    if op == "load"
                    else self.store(base, obj.text, other)
                )

    def names_of(self, node: int, dest: int) -> None:
        """`dest` holds the property names of the objects of `node`."""
        self.keys_of[node].append(dest)
        for obj in list(self.points.get(node, ())):
            self.list_keys(obj, dest)

    def list_keys(self, obj: Obj, dest: int) -> None:
        obj.key_lists.append(dest)
        for name in list(obj.fields):
            if name != "[]":
                self.add(dest, self.string(name))

    def load(self, base: int, name: str, dest: int) -> None:
        self.loads[base].append((name, dest))
        for obj in list(self.points.get(base, ())):
            self.read(obj, name, dest)

    def store(self, base: int, name: str, source: int) -> None:
        self.stores[base].append((name, source))
        for obj in list(self.points.get(base, ())):
            self.flow(source, self.member(obj, name))

    def call(self, callee: int, site: Call) -> None:
        self.calls[callee].append(site)
        for obj in list(self.points.get(callee, ())):
            self.invoke(obj, site)

    def spread(self, heir: int, parent: int) -> None:
        """Every object of `heir` has the members of every object of `parent`."""
        self.spreads[heir].append((None, parent))
        self.spreads[parent].append((heir, None))
        for a in list(self.points.get(heir, ())):
            for b in list(self.points.get(parent, ())):
                self.inherit(a, b)

    def invoke(self, obj: Obj, site: Call, proven: bool = True) -> None:
        if id(obj) in site.done:
            return
        site.done.add(id(obj))
        if obj.is_class and obj.unit is None and obj.base is not None and site.new:
            # no constructor of its own: `new Child()` runs the parent's
            self.call(obj.base, Call(site.unit, site.name, site.args, self.node(), new=True))
        if proven and obj.unit is not None and site.unit not in (None, obj.unit):
            assert site.unit is not None
            self.targets.setdefault(site.unit, {}).setdefault(site.name, set()).add(obj.unit)
        for param, arg in zip(obj.params, site.args, strict=False):
            self.flow(arg, param)
        if obj.rest is not None:
            for arg in site.args[len(obj.params) :]:
                self.store(obj.rest, "[]", arg)
        if obj.ret is not None:
            self.flow(obj.ret, site.result)
        if site.new and obj.proto is not None:
            self.add(site.result, obj.proto)
            if obj.this is not None:
                self.add(obj.this, obj.proto)
        elif site.receiver is not None and obj.this is not None:
            self.flow(site.receiver, obj.this)

    def solve(self) -> None:
        budget = 2_000_000  # a pathological program stops here with what is proven so far
        while self.todo and budget:
            budget -= 1
            node, obj = self.todo.pop()
            for dest in list(self.edges.get(node, ())):
                self.add(dest, obj)
            for name, dest in list(self.loads.get(node, ())):
                self.read(obj, name, dest)
            for name, source in list(self.stores.get(node, ())):
                self.flow(source, self.member(obj, name))
            for site in list(self.calls.get(node, ())):
                self.invoke(obj, site)
            for dest in list(self.keys_of.get(node, ())):
                self.list_keys(obj, dest)
            if obj.text is not None:
                for op, base, end in list(self.keyed.get(node, ())):
                    if op == "load":
                        self.load(base, obj.text, end)
                    else:
                        self.store(base, obj.text, end)
            for heir, parent in list(self.spreads.get(node, ())):
                other = self.points.get(heir if parent is None else parent, ())  # type: ignore[arg-type]
                for o in list(other):
                    self.inherit(obj, o) if parent is not None else self.inherit(o, obj)


@dataclass(eq=False)
class Module:
    path: Path
    exports: int  # node holding `module.exports`
    object: Obj  # the `module` object
    scope: Scope
    esm: bool = False


class JSFlow:
    """Analyses the project of `functions`; `targets(i)` lists what unit `i` calls."""

    def __init__(self, functions: Sequence[ParsedFunction], indexes: Sequence[int]) -> None:
        self.functions = functions
        self.solver = Solver()
        self.modules: dict[Path, Module] = {}
        self.pending: list[Module] = []
        self.units: dict[Path, dict[tuple[int, int], list[int]]] = {}
        for i in indexes:
            f = functions[i]
            by_lines = self.units.setdefault(Path(f.file_path).resolve(), {})
            by_lines.setdefault((f.start_line, f.end_line), []).append(i)
        folders = [str(p.parent) for p in self.units]
        self.resolver = Resolver(Path(os.path.commonpath(folders) if folders else os.curdir))
        self.types: dict[tuple[Path, str], int] = {}  # class or interface declared in a file
        # name -> units stored as that property somewhere, for receivers nothing is known of
        self.named: dict[str, dict[int, set[str]]] = {}  # -> the variables they are stored on
        # unit -> name -> (receiver node, receiver's first identifier, call site)
        self.unknown: dict[int, dict[str, list[tuple[int, str, Call]]]] = {}
        self.loose: dict[int, dict[str, set[int]]] = {}  # calls settled by member name
        self.bodies: dict[int, Obj] = {}  # unit -> its function
        self.external: dict[int, set[str]] = {}  # unit -> names called on library values
        self.libraries: set[int] = set()  # nodes bound to something outside the project
        for path in sorted(self.units):
            self.module(path)
        while self.pending:
            self.load(self.pending.pop())
        self.solver.solve()
        for _ in range(2):  # a call settled by name passes its arguments on too
            self.match_names()
            self.solver.solve()

    # ── modules ─────────────────────────────────────────
    def module(self, path: Path) -> Module:
        if (found := self.modules.get(path)) is None:
            s = self.solver
            holder, exports = Obj(), Obj()
            node = s.member(holder, "exports")
            s.add(node, exports)
            scope = Scope(None, outer=None)
            scope.names = {"exports": s.of(exports), "module": s.of(holder)}
            scope.this = s.of(exports)
            found = self.modules[path] = Module(path, node, holder, scope)
            self.pending.append(found)
        return found

    def load(self, module: Module) -> None:
        try:
            data = self.resolver.read(module.path, _MAX_BYTES)
        except OSError as exc:
            logger.warning("not analysed: %s (%s)", module.path, exc)
            return
        tree = Parser(_language(module.path.suffix)).parse(data)
        walker = _Walker(self, module)
        try:
            walker.declare(tree.root_node, module.scope)
            walker.statements(tree.root_node.named_children, module.scope)
        except RecursionError:
            logger.warning("not analysed, nested too deeply: %s", module.path)

    # ── results ─────────────────────────────────────────
    def targets(self, i: int) -> dict[str, set[int]]:
        return self.solver.targets.get(i, {})

    def by_name(self, i: int) -> dict[str, set[int]]:
        """Calls on receivers with no known value: project members stored under that name."""
        return self.loose.get(i, {})

    def digest(self, i: int) -> str:
        """What the analysis says of unit `i`; its links stand while this does."""
        found = [
            (name, sorted(self.functions[j].id for j in targets))
            for names in (self.targets(i), self.by_name(i))
            for name, targets in sorted(names.items())
        ]
        return hashlib.sha256(repr(found).encode()).hexdigest()[:16] if found else ""

    def match_names(self) -> None:
        for i, names in self.unknown.items():
            for name, receivers in names.items():
                if name in self.targets(i) or name in self.loose.get(i, {}):
                    continue
                if any(self.solver.points.get(r) or r in self.libraries for r, _, _ in receivers):
                    continue
                found = self.stored(i, name, {head for _, head, _ in receivers})
                if not found:
                    continue
                self.loose.setdefault(i, {})[name] = found
                if len(found) == 1 and (body := self.bodies.get(min(found))):
                    for _, _, site in receivers:
                        self.solver.invoke(body, site, proven=False)

    def stored(self, i: int, name: str, heads: set[str]) -> set[int]:
        stored = {j: v for j, v in self.named.get(name, {}).items() if j != i}
        own = self.functions[i].file_path
        # a mock in a test or an example never stands for the shipped object elsewhere
        shipped = {
            j: v
            for j, v in stored.items()
            if self.functions[j].file_path == own or not _aside(self.functions[j].file_path)
        }
        stored = shipped or stored
        # `res.send()` is the `send` stored on a variable called `res`
        if held := {j for j, v in stored.items() if v & heads}:
            return held
        return set() if name in _BUILTIN else set(stored)


def _aside(path: str) -> bool:
    return bool(_ASIDE.search(path))


class _Walker:
    """One module's syntax tree turned into constraints."""

    def __init__(self, flow: JSFlow, module: Module) -> None:
        self.flow, self.module = flow, module
        self.s = flow.solver
        self.used: dict[tuple[int, int], int] = {}
        # loop variable over an object's keys or entries -> that object
        self.keys: dict[str, int] = {}
        self.constants: set[str] = set()  # `for (const name of list)` variables

    @staticmethod
    def text(node: Node | None) -> str:
        return node.text.decode("utf-8", "replace") if node is not None and node.text else ""

    # ── declarations (hoisting) ─────────────────────────
    def bind(self, pattern: Node, scope: Scope) -> None:
        if pattern.type in (
            "identifier",
            "type_identifier",
            "shorthand_property_identifier_pattern",
        ):
            name = self.text(pattern)
            if name not in scope.names:
                scope.names[name] = self.s.node()
        else:
            for child in pattern.named_children:
                if child.type == "pair_pattern":
                    child = child.child_by_field_name("value") or child
                if child.type != "type_annotation":
                    self.bind(child, scope)

    def declare(self, root: Node, scope: Scope) -> None:
        """Names bound in the function or module body `root` (not in nested functions)."""
        todo = list(root.named_children)
        while todo:
            node = todo.pop()
            kind = node.type
            if (
                kind == "variable_declarator"
                or kind.endswith("function_declaration")
                or kind
                in (
                    "class_declaration",
                    "abstract_class_declaration",
                    "interface_declaration",
                    "enum_declaration",
                    "internal_module",
                )
            ):
                if name := node.child_by_field_name("name"):
                    self.bind(name, scope)
            elif kind == "import_clause":
                for child in node.named_children:
                    if child.type == "identifier":
                        self.bind(child, scope)
                    elif child.type == "namespace_import":
                        self.bind(child.named_children[-1], scope)
                    else:
                        for spec in child.named_children:
                            local = spec.child_by_field_name("alias") or spec.child_by_field_name(
                                "name"
                            )
                            if local is not None:
                                self.bind(local, scope)
            if kind not in _FUNCS and kind not in _CLASSES:
                todo += node.named_children

    # ── statements ──────────────────────────────────────
    def statements(self, nodes: list[Node], scope: Scope) -> None:
        for node in nodes:  # function declarations exist before the first statement runs
            inner = node.child_by_field_name("declaration") or node
            if inner.type.endswith("function_declaration"):
                self.declaration(inner, scope)
        for node in nodes:
            self.statement(node, scope)

    def declaration(self, node: Node, scope: Scope) -> int:
        obj = self.function(node, scope)
        name = self.text(node.child_by_field_name("name"))
        target = scope.find(name)
        if target is None:
            target = scope.names[name] = self.s.node()
        self.s.add(target, obj)
        return target

    def statement(self, node: Node, scope: Scope) -> None:
        kind = node.type
        s = self.s
        if kind.endswith("function_declaration"):
            return
        if kind == "import_statement":
            self.imports(node, scope)
        elif kind == "export_statement":
            self.export(node, scope)
        elif kind in _CLASSES:
            self.klass(node, scope)
        elif kind == "interface_declaration":
            self.interface(node, scope)
        elif kind in ("lexical_declaration", "variable_declaration"):
            for child in node.named_children:
                if child.type == "variable_declarator":
                    self.declarator(child, scope)
        elif kind == "return_statement":
            if node.named_children:
                value = self.expr(node.named_children[0], scope)
                if scope.ret is not None:
                    s.flow(value, scope.ret)
        elif kind == "for_in_statement":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if left is not None and right is not None:
                if left.type in ("identifier", "array_pattern", "object_pattern"):
                    self.bind(left, scope)
                    each = s.node()
                    s.load(self.expr(right, scope), "[]", each)
                    self.assign(left, each, scope)
                    if left.type == "identifier" and not any(c.type == "in" for c in node.children):
                        self.constants.add(self.text(left))
                if source := self.keyed(node, right, scope):
                    for name in _IDENTIFIER.findall(self.text(left)):
                        self.keys[name] = source
                if body := node.child_by_field_name("body"):
                    self.statement(body, scope)
        elif kind.endswith("_statement") or kind.endswith("_clause") or kind == "switch_body":
            for child in node.named_children:
                self.statement(child, scope)
        elif kind in ("switch_case", "switch_default", "statement_block"):
            self.statements(node.named_children, scope)
        elif kind in ("internal_module", "module"):
            if body := node.child_by_field_name("body"):
                self.statements(body.named_children, scope)
        elif kind not in ("comment", "type_alias_declaration", "ambient_declaration"):
            self.expr(node, scope)

    def keyed(self, loop: Node, right: Node, scope: Scope) -> int | None:
        """The object whose keys `loop` visits: `for in o`, `for of Object.entries(o)`."""
        if any(c.type == "in" for c in loop.children):
            return self.expr(right, scope)
        func, args = right.child_by_field_name("function"), right.child_by_field_name("arguments")
        if args is None or self.text(func) not in ("Object.keys", "Object.entries"):
            return None
        return self.expr(args.named_children[0], scope) if args.named_children else None

    def declarator(self, node: Node, scope: Scope) -> None:
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        if name is None:
            return
        source = self.expr(value, scope) if value is not None else self.s.node()
        self.annotated(node, source, scope)
        self.assign(name, source, scope)

    def annotated(self, node: Node, target: int, scope: Scope) -> None:
        """`x: Foo` may hold a Foo, whatever is assigned."""
        annotation = node.child_by_field_name("type")
        if annotation is None or not annotation.named_children:
            return
        todo = [annotation.named_children[0]]
        while todo:
            t = todo.pop()
            if t.type in ("union_type", "intersection_type", "parenthesized_type"):
                todo += t.named_children
                continue
            if t.type == "generic_type":
                t = t.child_by_field_name("name") or t
            if t.type == "type_identifier":
                self.instance(self.text(t), scope, target)

    def instance(self, cls: str, scope: Scope, target: int) -> None:
        """`target` may hold an instance of the class (or interface) named `cls`."""
        if (found := scope.find(cls)) is not None:
            instances = self.s.node()
            self.s.load(found, "prototype", instances)
            self.s.flow(instances, target)

    def assign(self, pattern: Node, source: int, scope: Scope) -> None:
        """Bind a name or destructuring pattern to the value at `source`."""
        s = self.s
        kind = pattern.type
        if kind in ("identifier", "shorthand_property_identifier_pattern"):
            name = self.text(pattern)
            target = scope.find(name)
            if target is None:
                target = self.module.scope.names[name] = s.node()
            s.flow(source, target)
            if source in self.flow.libraries:
                self.flow.libraries.add(target)
        elif kind == "object_pattern":
            for child in pattern.named_children:
                if child.type == "shorthand_property_identifier_pattern":
                    part = s.node()
                    s.load(source, self.text(child), part)
                    if source in self.flow.libraries:
                        self.flow.libraries.add(part)
                    self.assign(child, part, scope)
                elif child.type == "pair_pattern":
                    key, value = (
                        child.child_by_field_name("key"),
                        child.child_by_field_name("value"),
                    )
                    if key is not None and value is not None:
                        part = s.node()
                        s.load(source, self.text(key), part)
                        self.assign(value, part, scope)
                elif child.type == "object_assignment_pattern":
                    left = child.child_by_field_name("left")
                    right = child.child_by_field_name("right")
                    if left is not None and right is not None:
                        part = self.expr(right, scope)
                        s.load(source, self.text(left), part)
                        self.assign(left, part, scope)
                elif child.type == "rest_pattern" and child.named_children:
                    self.assign(child.named_children[0], source, scope)
        elif kind == "array_pattern":
            for child in pattern.named_children:
                part = s.node()
                s.load(source, "[]", part)
                self.assign(child, part, scope)
        elif kind == "assignment_pattern":
            left, right = (
                pattern.child_by_field_name("left"),
                pattern.child_by_field_name("right"),
            )
            if left is not None and right is not None:
                s.flow(self.expr(right, scope), source)
                self.assign(left, source, scope)
        elif kind == "member_expression":
            obj, prop = (
                pattern.child_by_field_name("object"),
                pattern.child_by_field_name("property"),
            )
            if obj is not None and prop is not None:
                self.write(self.expr(obj, scope), self.text(prop), source, self.text(obj))
        elif kind == "subscript_expression":
            obj, index = (
                pattern.child_by_field_name("object"),
                pattern.child_by_field_name("index"),
            )
            if obj is not None and index is not None:
                target = self.expr(obj, scope)
                if (copied := self.keys.get(self.text(index))) is not None:
                    s.spread(target, copied)  # `dst[key] = src[key]` copies every member
                else:
                    s.store(target, self.key(index), source)
                    if self.text(index) in self.constants:
                        s.by_key(self.expr(index, scope), "store", target, source)
                self.expr(index, scope)
        elif pattern.named_children:  # parenthesised, `x!`, `x as T`
            self.assign(pattern.named_children[0], source, scope)

    def key(self, index: Node) -> str:
        if index.type == "string":
            return self.text(index)[1:-1]
        return "[]"

    def write(self, base: int, name: str, source: int, holder: str = "") -> None:
        """`base.name = source`: a method stored on an object receives it as `this`."""
        self.s.store(base, name, source)
        if name == "__proto__":
            self.s.spread(base, source)
        for obj in list(self.s.points.get(source, ())):
            if obj.this is not None and name not in ("exports", "prototype"):
                self.s.flow(base, obj.this)
            if obj.unit is not None:
                self.named(name, obj.unit, holder)

    def named(self, name: str, unit: int, holder: str) -> None:
        held = self.flow.named.setdefault(name, {}).setdefault(unit, set())
        if holder:
            held.add(holder)

    # ── modules ─────────────────────────────────────────
    def required(self, spec: str) -> Module | None:
        found = self.flow.resolver.resolve(spec, self.module.path)
        return None if found is None else self.flow.module(found)

    def imported(self, spec: str, name: str | None) -> int:
        """The value of export `name` of `spec`; None: the namespace object."""
        s = self.s
        module = self.required(spec)
        out = s.node()
        if module is None:
            self.flow.libraries.add(out)
        elif name is None:
            s.flow(module.exports, out)
        else:
            s.load(module.exports, name, out)
            if name == "default" and not self.is_esm(module.path):
                s.flow(module.exports, out)
        return out

    def is_esm(self, path: Path) -> bool:
        try:
            data = self.flow.resolver.read(path, _MAX_BYTES)
        except OSError:
            return False
        return data.startswith((b"export ", b"import ")) or any(
            mark in data for mark in (b"\nexport ", b"\nimport ")
        )

    def imports(self, node: Node, scope: Scope) -> None:
        source = node.child_by_field_name("source")
        if source is None:  # TypeScript's `import x = require('m')`
            for child in node.named_children:
                if child.type == "import_require_clause" and child.named_children:
                    alias, path = child.named_children[0], child.child_by_field_name("source")
                    if path is not None:
                        self.bind(alias, self.module.scope)
                        self.assign(alias, self.imported(self.text(path)[1:-1], None), scope)
            return
        spec_ = self.text(source)[1:-1]
        for clause in node.named_children:
            if clause.type != "import_clause":
                continue
            for child in clause.named_children:
                if child.type == "identifier":
                    self.assign(child, self.imported(spec_, "default"), scope)
                elif child.type == "namespace_import":
                    self.assign(child.named_children[-1], self.imported(spec_, None), scope)
                else:
                    for item in child.named_children:
                        name = item.child_by_field_name("name")
                        bound = item.child_by_field_name("alias") or name
                        if bound is not None:
                            self.assign(bound, self.imported(spec_, self.text(name)), scope)

    def export(self, node: Node, scope: Scope) -> None:
        s = self.s
        source = node.child_by_field_name("source")
        spec = None if source is None else self.text(source)[1:-1]
        exports = self.module.exports
        default = any(c.type == "default" for c in node.children)
        if declaration := node.child_by_field_name("declaration"):
            if declaration.type.endswith("function_declaration"):
                names = [self.text(declaration.child_by_field_name("name"))]
            else:
                self.statement(declaration, scope)
                names = [
                    self.text(n.child_by_field_name("name"))
                    for n in (declaration, *declaration.named_children)
                    if n.child_by_field_name("name") is not None
                ]
            for exported in names:
                if (found := scope.find(exported)) is not None:
                    self.write(exports, "default" if default else exported, found)
        elif value := node.child_by_field_name("value"):
            self.write(exports, "default", self.expr(value, scope))
        elif any(c.type == "=" for c in node.children):  # `export = x`
            value_ = self.expr(node.named_children[0], scope)
            s.flow(value_, s.member(self.module.object, "exports"))
        clause = next((c for c in node.named_children if c.type == "export_clause"), None)
        if clause is not None:
            for item in clause.named_children:
                name = item.child_by_field_name("name")
                if name is None:
                    continue
                alias = self.text(item.child_by_field_name("alias") or name)
                if spec is not None:
                    self.write(exports, alias, self.imported(spec, self.text(name)))
                elif (found := scope.find(self.text(name))) is not None:
                    self.write(exports, alias, found)
        elif spec is not None:
            star = next((c for c in node.named_children if c.type == "namespace_export"), None)
            if star is not None:
                self.write(exports, self.text(star.named_children[-1]), self.imported(spec, None))
            else:
                s.spread(exports, self.imported(spec, None))

    # ── functions and classes ───────────────────────────
    def unit_of(self, node: Node) -> int | None:
        """The graph unit this function is; units and functions on the same lines pair in order."""
        key = (node.start_point[0] + 1, node.end_point[0] + 1)
        found = self.flow.units.get(self.module.path, {}).get(key)
        if not found:
            return None
        k = self.used.get(key, 0)
        self.used[key] = k + 1
        return found[k] if k < len(found) else None

    def function(
        self,
        node: Node,
        scope: Scope,
        this: Obj | None = None,
        home: Obj | None = None,
        parent: int | None = None,
    ) -> Obj:
        """The function object of `node`, its body analysed once."""
        s = self.s
        arrow = node.type == "arrow_function"
        unit = self.unit_of(node)
        inner = Scope(unit if unit is not None else scope.unit, outer=scope)
        obj = Obj(unit=unit, ret=s.node())
        if unit is not None:
            self.flow.bodies[unit] = obj
        inner.ret = obj.ret
        if arrow:
            inner.this, inner.home, inner.parent = scope.this, scope.home, scope.parent
        else:
            obj.this = inner.this = s.node()
            inner.home, inner.parent = home, parent
            if this is not None:
                s.add(obj.this, this)
            if node.type != "method_definition":
                obj.proto = Obj()
                s.add(s.member(obj, "prototype"), obj.proto)
                s.add(s.member(obj.proto, "constructor"), obj)
            own = node.child_by_field_name("name")
            if own is not None and node.type in ("function_expression", "function"):
                inner.names[self.text(own)] = s.of(obj)
        params = node.child_by_field_name("parameters")
        single = node.child_by_field_name("parameter")
        items = [single] if single is not None else list(params.named_children) if params else []
        for item in items:
            if item.type == "comment":
                continue
            pattern = item
            default = None
            if item.type in ("required_parameter", "optional_parameter"):
                pattern = item.child_by_field_name("pattern") or item
                default = item.child_by_field_name("value")
            elif item.type == "assignment_pattern":
                pattern = item.child_by_field_name("left") or item
                default = item.child_by_field_name("right")
            if pattern.type == "this":
                continue
            value = s.node()
            if pattern.type == "rest_pattern":
                holder = Obj()
                s.add(value, holder)
                obj.rest = value
                pattern = pattern.named_children[0]
            else:
                obj.params.append(value)
            self.bind(pattern, inner)
            if default is not None:
                s.flow(self.expr(default, inner), value)
            self.annotated(item, value, scope)
            self.assign(pattern, value, inner)
            shorthand = any(c.type in ("accessibility_modifier", "readonly") for c in item.children)
            if shorthand and inner.this is not None and pattern.type == "identifier":
                self.write(inner.this, self.text(pattern), value)  # `constructor(private x)`
        self.annotated_return(node, obj, scope)
        body = node.child_by_field_name("body")
        if body is None:
            return obj
        if body.type == "statement_block":
            self.declare(body, inner)
            self.statements(body.named_children, inner)
        else:
            s.flow(self.expr(body, inner), obj.ret)  # type: ignore[arg-type]
        return obj

    def annotated_return(self, node: Node, obj: Obj, scope: Scope) -> None:
        annotation = node.child_by_field_name("return_type")
        if annotation is None or not annotation.named_children or obj.ret is None:
            return
        named = annotation.named_children[0]
        if named.type == "generic_type":
            named = named.child_by_field_name("name") or named
        if named.type == "type_identifier":
            self.instance(self.text(named), scope, obj.ret)

    def interface(self, node: Node, scope: Scope) -> None:
        """An interface is a type only; whoever implements it adds its members."""
        name = self.text(node.child_by_field_name("name"))
        target = scope.find(name)
        if target is not None:
            declared = Obj(proto=Obj())
            self.s.add(target, declared)
            self.s.add(self.s.member(declared, "prototype"), declared.proto)  # type: ignore[arg-type]

    def klass(self, node: Node, scope: Scope) -> Obj:
        s = self.s
        cls = Obj(proto=Obj(), this=None, is_class=True, ret=None)
        proto = cls.proto
        assert proto is not None
        s.add(s.member(cls, "prototype"), proto)
        name = node.child_by_field_name("name")
        inner = Scope(scope.unit, outer=scope, this=scope.this, ret=scope.ret)
        if name is not None:
            target = scope.find(self.text(name)) if node.type != "class" else None
            if target is not None:
                s.add(target, cls)
            inner.names[self.text(name)] = s.of(cls)
        parent_node: int | None = None
        for child in node.named_children:
            if child.type != "class_heritage":
                continue
            clauses = [c for c in child.named_children if c.type == "extends_clause"]
            values = (
                [c.child_by_field_name("value") for c in clauses]
                if clauses or any(c.type == "implements_clause" for c in child.named_children)
                else list(child.named_children)
            )
            for value in values:
                if value is not None:
                    parent_node = self.expr(value, scope)
            for clause in child.named_children:
                if clause.type == "implements_clause":
                    for t in clause.named_children:  # a value typed as the interface runs us
                        if (found := scope.find(self.text(t))) is not None:
                            instances = s.node()
                            s.load(found, "prototype", instances)
                            s.spread(instances, s.of(proto))
        home = Obj()  # what `super.x` means: filled from the base class
        if parent_node is not None:
            cls.base = parent_node
            s.spread(s.of(cls), parent_node)
            base = s.node()
            s.load(parent_node, "prototype", base)
            s.spread(s.of(proto), base)
            s.spread(s.of(home), base)
        body = node.child_by_field_name("body")
        for member in body.named_children if body else []:
            if member.type == "method_definition":
                label = member.child_by_field_name("name")
                key = self.text(label)
                static = any(c.type == "static" for c in member.children)
                obj = self.function(
                    member, inner, this=cls if static else proto, home=home, parent=parent_node
                )
                if key == "constructor":
                    cls.unit, cls.params, cls.rest = obj.unit, obj.params, obj.rest
                    cls.this = obj.this
                    continue
                if key.startswith("["):
                    key = "[]"
                holder = cls if static else proto
                accessor = {c.type for c in member.children} & {"get", "set"}
                if "get" in accessor and obj.ret is not None:
                    s.flow(obj.ret, s.member(holder, key))
                elif not accessor:
                    s.add(s.member(holder, key), obj)
                    if obj.unit is not None:
                        self.named(key, obj.unit, "")
            elif member.type in ("public_field_definition", "field_definition"):
                label = member.child_by_field_name("name") or member.child_by_field_name("property")
                value = member.child_by_field_name("value")
                if label is None:
                    continue
                static = any(c.type == "static" for c in member.children)
                holder = cls if static else proto
                scope_ = Scope(scope.unit, outer=inner, this=s.of(holder))
                source = self.expr(value, scope_) if value is not None else s.node()
                self.annotated(member, source, scope)
                s.flow(source, s.member(holder, self.text(label)))
        return cls

    # ── expressions ─────────────────────────────────────
    def expr(self, node: Node, scope: Scope) -> int:
        """The node holding the value of expression `node`."""
        s = self.s
        kind = node.type
        if kind in ("identifier", "shorthand_property_identifier"):
            name = self.text(node)
            found = scope.find(name)
            if found is None:  # a global: one shared slot per module
                found = self.module.scope.names[name] = s.node()
                self.flow.libraries.add(found)
            return found
        if kind == "this":
            return scope.this if scope.this is not None else s.node()
        if kind == "super":
            return s.of(scope.home) if scope.home is not None else s.node()
        if kind == "member_expression":
            obj, prop = node.child_by_field_name("object"), node.child_by_field_name("property")
            if obj is None or prop is None:
                return s.node()
            base, out = self.expr(obj, scope), s.node()
            s.load(base, self.text(prop), out)
            if base in self.flow.libraries:
                self.flow.libraries.add(out)
            return out
        if kind == "subscript_expression":
            obj, index = node.child_by_field_name("object"), node.child_by_field_name("index")
            if obj is None or index is None:
                return s.node()
            base, out = self.expr(obj, scope), s.node()
            key = self.expr(index, scope)
            s.load(base, self.key(index), out)
            if self.text(index) in self.constants:
                s.by_key(key, "load", base, out)
            return out
        if kind in ("call_expression", "new_expression"):
            return self.call(node, scope)
        if kind in _FUNCS:
            return s.of(self.function(node, scope))
        if kind in _CLASSES:
            return s.of(self.klass(node, scope))
        if kind == "object":
            return self.literal(node, scope)
        if kind == "array":
            holder = Obj()
            items = s.member(holder, "[]")
            for child in node.named_children:
                if child.type == "string":
                    s.add(items, s.string(self.text(child)[1:-1]))
                elif child.type == "spread_element" and child.named_children:
                    s.load(self.expr(child.named_children[0], scope), "[]", items)
                else:
                    s.flow(self.expr(child, scope), items)
            return s.of(holder)
        if kind in ("assignment_expression", "augmented_assignment_expression"):
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if left is None or right is None:
                return s.node()
            value = self.expr(right, scope)
            self.assign(left, value, scope)
            return value
        out = s.node()
        if kind in ("ternary_expression", "binary_expression", "sequence_expression"):
            condition = node.child_by_field_name("condition")
            for child in node.named_children:
                value = self.expr(child, scope)
                if condition is None or child.id != condition.id:
                    s.flow(value, out)
        elif kind in ("as_expression", "satisfies_expression", "type_assertion"):
            children = node.named_children
            if children:
                value_node = children[-1] if kind == "type_assertion" else children[0]
                s.flow(self.expr(value_node, scope), out)
        else:  # await, parentheses, `x!`, unary, template strings, JSX
            for child in node.named_children:
                value = self.expr(child, scope)
                if kind in (
                    "await_expression",
                    "parenthesized_expression",
                    "non_null_expression",
                    "yield_expression",
                ):
                    s.flow(value, out)
                    if value in self.flow.libraries:
                        self.flow.libraries.add(out)
        return out

    def literal(self, node: Node, scope: Scope) -> int:
        s = self.s
        holder = Obj()
        out = s.of(holder)
        for child in node.named_children:
            if child.type == "pair":
                key, value = child.child_by_field_name("key"), child.child_by_field_name("value")
                if key is None or value is None:
                    continue
                computed = key.type == "computed_property_name" and key.named_children
                if computed and (copied := self.keys.get(self.text(key.named_children[0]))):
                    s.spread(out, copied)  # `{...acc, [key]: value}` in a loop over `source`
                    continue
                name = self.text(key).strip("\"'")
                source = self.expr(value, scope)
                self.write(out, "[]" if key.type == "computed_property_name" else name, source)
            elif child.type == "method_definition":
                name = self.text(child.child_by_field_name("name"))
                obj = self.function(child, scope, this=holder)
                accessor = {c.type for c in child.children} & {"get", "set"}
                if "get" in accessor and obj.ret is not None:
                    s.flow(obj.ret, s.member(holder, name))
                elif not accessor:
                    self.write(out, name, s.of(obj))
            elif child.type == "shorthand_property_identifier":
                self.write(out, self.text(child), self.expr(child, scope))
            elif child.type == "spread_element" and child.named_children:
                s.spread(out, self.expr(child.named_children[0], scope))
        return out

    def call(self, node: Node, scope: Scope) -> int:
        s = self.s
        new = node.type == "new_expression"
        func = node.child_by_field_name("constructor" if new else "function")
        args_node = node.child_by_field_name("arguments")
        if func is None:
            return s.node()
        args: list[int] = []
        if args_node is not None and args_node.type == "arguments":
            for arg in args_node.named_children:
                if arg.type == "spread_element" and arg.named_children:
                    each = s.node()
                    s.load(self.expr(arg.named_children[0], scope), "[]", each)
                    args.append(each)
                elif arg.type != "comment":
                    args.append(self.expr(arg, scope))
        elif args_node is not None:  # tagged template
            self.expr(args_node, scope)
        if func.type == "identifier" and self.text(func) == "require" and args_node is not None:
            first = args_node.named_children[:1]
            if first and first[0].type == "string":
                return self.imported(self.text(first[0])[1:-1], None)
        if func.type == "import" and args_node is not None:
            first = args_node.named_children[:1]
            if first and first[0].type == "string":
                return self.imported(self.text(first[0])[1:-1], None)
        result = s.node()
        receiver: int | None = None
        unknown: tuple[int, str] | None = None
        name = self.text(func)
        if func.type == "member_expression":
            obj, prop = func.child_by_field_name("object"), func.child_by_field_name("property")
            if obj is None or prop is None:
                return result
            name = self.text(prop)
            receiver = self.expr(obj, scope)
            callee = s.node()
            s.load(receiver, name, callee)
            if obj.type == "super":
                receiver = scope.this
            elif scope.unit is not None and not new:
                head = _IDENTIFIER.match(self.text(obj))
                unknown = (receiver, head.group() if head else "")
            if receiver is not None and receiver in self.flow.libraries:
                self.flow.libraries.add(result)
            if self.builtin(obj, name, receiver, args, result, scope.unit):
                return result
        elif func.type == "super":
            if scope.parent is not None:
                site = Call(scope.unit, "super", args, result, receiver=scope.this)
                s.call(scope.parent, site)
            return result
        else:
            callee = self.expr(func, scope)
            if callee in self.flow.libraries:
                self.flow.libraries.add(result)
        if name in _MIXINS and len(args) >= 2:
            if name == "inherits":
                heirs, parents = s.node(), s.node()
                s.load(args[0], "prototype", heirs)
                s.load(args[1], "prototype", parents)
                s.spread(heirs, parents)
            else:
                for other in args[1:]:
                    s.spread(args[0], other)
                s.flow(args[0], result)
        site = Call(scope.unit, name, args, result, receiver=receiver, new=new)
        if unknown is not None and scope.unit is not None:
            sites = self.flow.unknown.setdefault(scope.unit, {}).setdefault(name, [])
            sites.append((*unknown, site))
        s.call(callee, site)
        return result

    def builtin(
        self,
        obj: Node,
        name: str,
        receiver: int | None,
        args: list[int],
        result: int,
        unit: int | None,
    ) -> bool:
        """`Object.create`, and `f.call` / `f.apply` / `f.bind` of a project function."""
        s = self.s
        if self.text(obj) == "Object" and name in ("create", "freeze", "seal"):
            if args and name == "create":
                made = s.of(Obj())
                s.spread(made, args[0])
                s.flow(made, result)
            elif args:
                s.flow(args[0], result)
            return True
        if self.text(obj) == "Object" and name == "keys" and args:
            listed = Obj()
            s.names_of(args[0], s.member(listed, "[]"))
            s.add(result, listed)
            return True
        if name in ("call", "apply", "bind") and receiver is not None:
            this = args[0] if args else None
            rest = args[1:] if name != "apply" else []
            s.call(receiver, Call(unit, name, rest, s.node(), receiver=this))
            if name == "bind":
                s.flow(receiver, result)
            return True
        return False
