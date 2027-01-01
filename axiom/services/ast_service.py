"""Multi-language AST parser (tree-sitter) extracting function units, calls and imports.

Supports Python, JavaScript/JSX, TypeScript/TSX, Go, C, C++, Rust and Java. Every grammar
wheel is a hard dependency; a broken install fails the file with `ParseError`.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import logging
import operator
import os
import posixpath
import re
import stat
import threading
import time
from bisect import bisect_left, bisect_right
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

from axiom.core.safe_open import ProjectDir, read_beneath

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 1_500_000

EXT_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".cpp": "cpp",
    ".c": "c",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".h": "cpp",
    ".rs": "rust",
    ".java": "java",
}

# Grammar wheel (module, loader fn) per grammar key; ".tsx" needs its own grammar.
_GRAMMARS: dict[str, tuple[str, str]] = {
    "python": ("tree_sitter_python", "language"),
    "javascript": ("tree_sitter_javascript", "language"),
    "typescript": ("tree_sitter_typescript", "language_typescript"),
    "tsx": ("tree_sitter_typescript", "language_tsx"),
    "go": ("tree_sitter_go", "language"),
    "c": ("tree_sitter_c", "language"),
    "cpp": ("tree_sitter_cpp", "language"),
    "rust": ("tree_sitter_rust", "language"),
    "java": ("tree_sitter_java", "language"),
}


@dataclass(frozen=True)
class _Cfg:
    """Per-language AST node vocabulary."""

    funcs: frozenset[str]
    classes: frozenset[str]
    calls: frozenset[str]
    namespaces: frozenset[str] = frozenset()


_JS_FUNCS = frozenset(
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
_JS = _Cfg(
    _JS_FUNCS,
    frozenset({"class_declaration", "class"}),
    frozenset({"call_expression", "new_expression"}),
)
_CFGS: dict[str, _Cfg] = {
    "python": _Cfg(
        frozenset({"function_definition", "lambda"}),
        frozenset({"class_definition"}),
        frozenset({"call"}),
    ),
    "javascript": _JS,
    "typescript": _JS,
    "go": _Cfg(
        frozenset({"function_declaration", "method_declaration"}),
        frozenset(),
        frozenset({"call_expression"}),
    ),
    "c": _Cfg(
        frozenset({"function_definition"}),
        frozenset(),
        # macro_type_specifier: `for_each_x(a) stmt;` in a block reads as a macro type
        # (and `stmt(..)` as its declarator, see _query)
        frozenset({"call_expression", "macro_type_specifier"}),
    ),
    "cpp": _Cfg(
        frozenset({"function_definition"}),
        frozenset({"class_specifier", "struct_specifier"}),
        frozenset({"call_expression"}),
        frozenset({"namespace_definition"}),
    ),
    "rust": _Cfg(
        frozenset({"function_item"}),
        frozenset({"impl_item", "trait_item"}),
        frozenset({"call_expression", "macro_invocation"}),
        frozenset({"mod_item"}),
    ),
    "java": _Cfg(
        frozenset({"method_declaration", "constructor_declaration"}),
        frozenset(
            {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration"}
        ),
        frozenset({"method_invocation", "object_creation_expression"}),
    ),
}

_NAME_NODES = frozenset(
    {"identifier", "field_identifier", "property_identifier", "type_identifier", "name"}
)
_SELF_RECEIVERS = frozenset({"self", "this", "cls", "super", "super()", "Self"})


@dataclass
class ParsedFunction:
    """A single function extracted from source (PRD §7.1 data structure)."""

    id: str
    file_path: str
    language: str
    function_name: str
    start_line: int
    end_line: int
    source_text: str
    calls: list[str] = field(default_factory=list)
    called_by: list[str] = field(default_factory=list)
    # local bound name -> dotted import target (file level, shared by every function in the file)
    imports: dict[str, str] = field(default_factory=dict)
    last_modified: datetime = field(default_factory=lambda: datetime.now(UTC))
    content_hash: str = ""
    qualified_name: str = ""
    class_name: str = ""  # innermost enclosing class / impl type / receiver ("" for free functions)
    call_refs: list[list[str]] = field(default_factory=list)  # [callee, receiver] per distinct call
    class_bases: list[str] = field(default_factory=list)  # base classes / traits of class_name
    # file level, like `imports`: classes with no method of their own -> their ancestors
    bare_classes: dict[str, list[str]] = field(default_factory=dict)
    # file level too: module variable -> the call or annotation that types it (Python)
    module_vars: dict[str, str] = field(default_factory=dict)
    # file level too: `name` / `Cls.name` bound at module or class level to a dotted name (Python)
    value_refs: dict[str, str] = field(default_factory=dict)
    decorators: list[str] = field(default_factory=list)  # `@app.route(..)`, `#[test]`, ...
    decorator_line: int = 0  # line of the first decorator/attribute/annotation (0 = none)
    sql_consts: list[str] = field(default_factory=list)  # module-level SQL string names it uses
    stub_words: int = 0  # times its own name is written in its skipped `@overload` stubs
    public_name: str = ""  # qualified_name with source text reduced to its kind ("" if none)

    def __post_init__(self) -> None:
        if not self.qualified_name:
            self.qualified_name = self.function_name

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe dict with every field (inverse of `from_dict`)."""
        return {
            "id": self.id,
            "file_path": self.file_path,
            "language": self.language,
            "function_name": self.function_name,
            "qualified_name": self.qualified_name,
            "class_name": self.class_name,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "source_text": self.source_text,
            "calls": list(self.calls),
            "call_refs": [list(r) for r in self.call_refs],
            "class_bases": list(self.class_bases),
            "decorators": list(self.decorators),
            "called_by": list(self.called_by),
            "imports": dict(self.imports),
            "last_modified": self.last_modified.isoformat(),
            "content_hash": self.content_hash,
            **({"sql_consts": list(self.sql_consts)} if self.sql_consts else {}),
            **({"bare_classes": dict(self.bare_classes)} if self.bare_classes else {}),
            **({"module_vars": dict(self.module_vars)} if self.module_vars else {}),
            **({"value_refs": dict(self.value_refs)} if self.value_refs else {}),
            **({"decorator_line": self.decorator_line} if self.decorator_line else {}),
            **({"stub_words": self.stub_words} if self.stub_words else {}),
            **({"public_name": self.public_name} if self.public_name else {}),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ParsedFunction:
        """Rebuild from `to_dict` output; tolerant of missing optional keys."""
        lm = d.get("last_modified")
        try:
            stamp = datetime.fromisoformat(lm) if lm else datetime.now(UTC)
        except (TypeError, ValueError):
            stamp = datetime.now(UTC)
        text = d.get("source_text", "")
        return cls(
            id=d["id"],
            file_path=d["file_path"],
            language=d["language"],
            function_name=d["function_name"],
            start_line=int(d.get("start_line", 0)),
            end_line=int(d.get("end_line", 0)),
            source_text=text,
            calls=list(d.get("calls", [])),
            called_by=list(d.get("called_by", [])),
            imports=dict(d.get("imports", {})),
            last_modified=stamp,
            content_hash=d.get("content_hash") or (content_hash(text) if text else ""),
            qualified_name=d.get("qualified_name", ""),
            class_name=d.get("class_name", ""),
            call_refs=[list(r) for r in d.get("call_refs", [])],
            class_bases=list(d.get("class_bases", [])),
            decorators=list(d.get("decorators", [])),
            sql_consts=list(d.get("sql_consts", [])),
            bare_classes=dict(d.get("bare_classes", {})),
            module_vars=dict(d.get("module_vars", {})),
            value_refs=dict(d.get("value_refs", {})),
            decorator_line=int(d.get("decorator_line", 0)),
            stub_words=int(d.get("stub_words", 0)),
            public_name=d.get("public_name", ""),
        )


def function_id(file_path: str, qualified_name: str, ordinal: int = 0) -> str:
    """Stable id: depends on file, qualified name and duplicate ordinal, never on line numbers."""
    raw = f"{file_path}\0{qualified_name}\0{ordinal}"
    return "sha256:" + hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:32]


def content_hash(text: str) -> str:
    """SHA-256 hex digest of the source text."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def detect_language(file_path: str) -> str | None:
    """Language name for a file path, or None if unsupported."""
    return EXT_TO_LANG.get(Path(file_path).suffix.lower())


_ITEM_KEY = operator.itemgetter(0, 1)  # (start_byte, -end_byte)


@dataclass
class _Unit:
    """Function under construction during the AST walk."""

    node: Any
    name: str
    qname: str
    class_name: str
    calls: dict[tuple[str, str], None] = field(default_factory=dict)  # ordered set
    bases: tuple[str, ...] = ()
    head: Any = None  # first node of the unit when the header is outside `node` (C macros)
    is_test: bool = False  # a JS/TS test, suite or hook callback
    is_stub: bool = False  # a Python `@overload` stub
    segment: str = ""  # how the name may leave the box: itself, or its kind if it is source text
    public_qname: str = ""


class ParseError(RuntimeError):
    """A file could not be read or parsed; says nothing about what it contains."""


class Binding(NamedTuple):
    """An assignment outside any function body."""

    names: list[str]  # bound or mutated
    line: int
    end_line: int
    reads: set[str]  # every identifier inside it
    code: tuple[str, ...]  # its tokens without comments


_MACRO_TOKEN = re.compile(  # comment | string | word | any other character
    r"""/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\w+|\S""", re.S
)


class Module(NamedTuple):
    """What `check --base` needs to know about a whole file."""

    bindings: list[Binding]
    mentions: list[tuple[int, str]]  # (line, name) of every identifier
    bare: list[tuple[int, str]]  # the same without member names (`append` in `CMDS.append`)
    errors: list[tuple[int, int]]  # line spans that did not parse


# parent node type -> field holding the name after the dot
_MEMBER_FIELDS = {
    "attribute": "attribute",  # python
    "member_expression": "property",  # js/ts
    "selector_expression": "field",  # go
    "field_expression": "field",  # c/cpp/rust
    "field_access": "field",  # java
    "method_invocation": "name",  # java `a.b()`
}


def _is_member_name(node: Any) -> bool:
    """Whether the identifier is the `b` of `a.b` (not a name of its own)."""
    parent = node.parent
    if parent is None or (field_name := _MEMBER_FIELDS.get(parent.type)) is None:
        return False
    if parent.type == "method_invocation" and parent.child_by_field_name("object") is None:
        return False  # a plain call `b()`
    child = parent.child_by_field_name(field_name)
    return child is not None and bool(child.id == node.id)


def _code_tokens(node: Any) -> tuple[str, ...]:
    """Leaf token texts of a node, comments left out, so only real edits make two differ."""
    out: list[str] = []
    todo = [node]
    while todo:
        n = todo.pop()
        if n.type.endswith("comment"):
            continue
        if n.child_count:
            todo.extend(reversed(n.children))
        elif n.type == "preproc_arg":  # a macro body is one raw token, comments included
            out += [
                t
                for t in _MACRO_TOKEN.findall(_node_text(n))
                if not t.startswith("/") or len(t) == 1
            ]
        else:
            out.append(_node_text(n))
    return tuple(out)


def _last_line(node: Any) -> int:
    """1-based last line of a node (one ending at column 0, like a #define, ends a line earlier)."""
    row, column = node.end_point
    return int(row if column == 0 and row > node.start_point[0] else row + 1)


def _error_lines(root: Any) -> list[tuple[int, int]]:
    """Line spans of the parse errors and missing tokens under `root`."""
    spans: list[tuple[int, int]] = []
    todo = [root]
    while todo:
        n = todo.pop()
        if n.is_error or n.is_missing:
            spans.append((n.start_point[0] + 1, _last_line(n)))
        elif n.has_error:
            todo.extend(n.children)
    return spans


class ASTParser:
    """Parses source files into `ParsedFunction` units (tree-sitter)."""

    def __init__(self) -> None:
        self._local = threading.local()  # a tree-sitter Parser serves one thread at a time
        self._queries: dict[tuple[Any, str], Any] = {}

    def _parser_for(self, grammar: str) -> Any:
        """This thread's tree-sitter Parser for a grammar key, built on first use."""
        parsers: dict[str, Any] = self._local.__dict__.setdefault("parsers", {})
        if grammar not in parsers:
            from tree_sitter import Language, Parser

            module_name, fn_name = _GRAMMARS[grammar]
            mod = importlib.import_module(module_name)
            parsers[grammar] = Parser(Language(getattr(mod, fn_name)()))
        return parsers[grammar]

    def _query(self, parser: Any, language: str) -> Any:
        """Cached tree-sitter Query selecting function, class, namespace, call and import nodes."""
        from tree_sitter import Query

        lang = parser.language
        key = (lang, language)
        q = self._queries.get(key)
        if q is None:
            cfg = _CFGS[language]
            groups = [
                ("f", cfg.funcs),
                ("c", cfg.classes),
                ("n", cfg.namespaces),
                ("call", cfg.calls),
                ("i", _IMPORT_NODES.get(language, frozenset())),
            ]
            if language in ("javascript", "typescript"):
                groups.append(("v", frozenset({"variable_declarator"})))
            parts = []
            if language == "c":  # bodies of `MACRO(a, b) { .. }` definitions (_c_macro_head)
                scopes = "translation_unit ERROR preproc_if preproc_ifdef preproc_else preproc_elif"
                parts += [f"({p} (compound_statement) @f)" for p in scopes.split()]
            if language == "c":
                parts.append(
                    "(declaration type: (macro_type_specifier) "
                    "declarator: (function_declarator) @call)"
                )
            for cap, kinds in groups:
                # node kinds absent as *named* nodes in this grammar can never match
                ok = sorted(k for k in kinds if lang.id_for_node_kind(k, True) is not None)
                if ok:
                    parts.append("[" + " ".join(f"({k})" for k in ok) + f"] @{cap}")
            q = self._queries[key] = Query(lang, "\n".join(parts))
        return q

    def parse_file(self, file_path: str, source: str | None = None) -> list[ParsedFunction]:
        """Parse a file into functions. Reads from disk if source is None.

        Raises ParseError if the file cannot be read or the parser itself fails; syntax errors are
        not failures (tree-sitter recovers from them).
        """
        language = detect_language(file_path)
        if language is None:
            return []
        try:
            if source is None:
                path = Path(file_path)
                if path.stat().st_size > MAX_FILE_BYTES:
                    logger.info("skipping %s: larger than %d bytes", file_path, MAX_FILE_BYTES)
                    return []
                source = path.read_text(encoding="utf-8", errors="replace")
            elif len(source) > MAX_FILE_BYTES:
                return []
            if not source.strip():
                return []
            grammar = "tsx" if file_path.lower().endswith(".tsx") else language
            parser = self._parser_for(grammar)
            return self._parse_tree_sitter(parser, file_path, language, source)
        except Exception as exc:  # noqa: BLE001 - one typed error, never a silent empty result
            raise ParseError(f"{type(exc).__name__}: {exc}") from exc

    # ── tree-sitter path ────────────────────────────────
    def _parse_tree_sitter(
        self, parser: Any, file_path: str, language: str, source: str
    ) -> list[ParsedFunction]:
        from tree_sitter import QueryCursor

        data = source.encode("utf-8", "replace")
        code = data
        if language == "c" and b"__cplusplus" in data:
            code = _C_CPLUSPLUS.sub(_spaces, data)  # same offsets: text still comes from data
        if language in ("c", "cpp") and b"#el" in code:
            code = _C_TWO_HEADS.sub(_first_head, code)
        tree = parser.parse(code)
        chunks = []
        if language in ("c", "cpp") and tree.root_node.has_error:
            chunks = _recover_c(parser, code, tree)
        imports: dict[str, str] = {}
        shadowed: set[str] = set()  # names a module-level Python `def` has rebound so far

        def text(n: Any) -> str:
            return data[n.start_byte : n.end_byte].decode("utf-8", "replace")

        def field_text(n: Any, name: str) -> str:
            c = n.child_by_field_name(name)
            return text(c) if c is not None else ""

        def callee(n: Any) -> tuple[str, str] | None:
            return _callee(n, language, text)

        # One C-side query pulls every relevant node; a byte-range scope stack replaces the walk.
        units: list[_Unit] = []
        done: list[_Unit] = []
        file_bases: dict[str, tuple[str, ...]] = {}
        # scope stack: (end_byte, name, is_class, bases, unit-or-None)
        scopes: list[tuple[int, str, bool, tuple[str, ...], _Unit | None]] = []
        items: list[tuple[int, int, str, Any]] = []
        cursor = QueryCursor(self._query(parser, language))
        js_tests = language in ("javascript", "typescript") and bool(
            _JS_TEST_FILE.search(file_path)
        )
        for kind, nodes in cursor.captures(tree.root_node).items():
            items.extend((n.start_byte, -n.end_byte, kind, n) for n in nodes)
        if chunks:  # recovered chunks replace what the whole-file parse saw there
            los = [c[0] for c in chunks]
            items = [
                it
                for it in items
                if not ((i := bisect_right(los, it[0]) - 1) >= 0 and it[0] < chunks[i][1])
            ]
            for _lo, _hi, part in chunks:
                for kind, nodes in cursor.captures(part.root_node).items():
                    items.extend((n.start_byte, -n.end_byte, kind, n) for n in nodes)
        items.sort(key=_ITEM_KEY)  # document pre-order: outer node before the nodes it contains
        for start, neg_end, kind, node in items:
            while scopes and scopes[-1][0] <= start:
                if scopes.pop()[4] is not None:
                    units.pop()
            if kind == "f":
                head = _c_macro_head(node, data) if language == "c" else None
                info = (head.text, "") if head else _func_info(node, language, text)
                test_name = _js_test_name(node, text) if js_tests else ""
                if test_name:
                    info = (test_name, "")
                elif units and units[-1].is_test and node.parent.type == "arguments":
                    info = None  # `const r = xs.map(x => f(x))` in a test: the test's calls
                if info is not None:
                    name, recv = info
                    prefix = [s[1] for s in scopes if s[1]]
                    public = [s[4].segment if s[4] else s[1] for s in scopes if s[1]]
                    cs = next((s for s in reversed(scopes) if s[2]), None)
                    cls, bases = (cs[1], cs[3]) if cs else ("", ())
                    if recv:
                        bases = ()
                        prefix += recv.split(".")
                        public += recv.split(".")
                        cls = recv.split(".")[-1]
                    unit = _Unit(node, name, ".".join(prefix + [name]), cls, bases=bases)
                    unit.head = head
                    if head:  # `MACRO(a, "x")`: only the macro's name is an identifier
                        unit.segment = name.split("(")[0]
                    elif test_name:
                        unit.segment = test_name.split(":")[0]
                    elif language in ("javascript", "typescript") and _route_call(node, text):
                        unit.segment = name.split()[0]
                    elif language in ("javascript", "typescript") and _has_literal_key(node):
                        unit.segment = "method"
                    else:
                        unit.segment = name
                    unit.public_qname = ".".join(public + [unit.segment])
                    unit.is_test = bool(test_name)
                    if language == "python":
                        unit.is_stub = _is_overload(_decorators(node, data)[0], imports, shadowed)
                        outer = node.parent
                        if outer is not None and outer.type == "decorated_definition":
                            outer = outer.parent
                        if not unit.is_stub and outer is not None and outer.type == "module":
                            shadowed.add(name)
                    units.append(unit)
                    done.append(unit)
                    scopes.append((-neg_end, name, False, (), unit))
            elif kind == "c":
                cname = _class_name(node, language, text)
                if cname is not None:
                    file_bases.setdefault(cname, _class_bases(node, text, language))
                    scopes.append((-neg_end, cname, True, tuple(file_bases[cname]), None))
            elif kind == "n":
                scopes.append((-neg_end, field_text(node, "name"), False, (), None))
            elif kind == "call":
                if js_tests and _js_is_registration(node, text):
                    continue  # `it(..)` is the framework's, never a project function
                if units:
                    if node.type == "macro_invocation":
                        for found in _macro_calls(node, data):
                            units[-1].calls.setdefault(found)
                    elif (ref := _call_ref(node, language, callee)) is not None:
                        units[-1].calls.setdefault(ref)
            elif kind == "i":
                _collect_imports(node, language, text, imports)
                if shadowed:  # a later import takes the name back
                    bound: dict[str, str] = {}
                    _collect_imports(node, language, text, bound)
                    shadowed -= bound.keys()
                    if "*typing" in bound or "*typing_extensions" in bound:
                        shadowed.discard("overload")
            else:  # "v": variable_declarator (JS/TS require)
                _collect_require(node, text, imports)

        sql_names = _sql_constants(source) if language == "python" else []
        counts: dict[str, int] = {}
        stub_words: dict[str, int] = {}
        functions: list[ParsedFunction] = []
        with_methods = {u.class_name for u in done}
        bare_classes = (
            {c: _ancestors(b, file_bases) for c, b in file_bases.items() if c not in with_methods}
            if language == "python"
            else {}
        )
        module_vars = _module_vars(source) if language == "python" else {}
        value_refs = _value_refs(source) if language == "python" else {}
        for u in sorted(done, key=lambda x: x.node.start_byte):
            head = u.head or u.node
            if u.is_stub:
                stub = data[u.node.start_byte : u.node.end_byte].decode("utf-8", "replace")
                seen = len(re.findall(rf"\b{re.escape(u.name)}\b", stub))
                stub_words[u.qname] = stub_words.get(u.qname, 0) + seen
                continue  # a typing stub: the implementation is the unit
            decorators, decorator_line = _decorators(u.node, data)
            ordinal = counts.get(u.qname, 0)
            counts[u.qname] = ordinal + 1
            body = data[head.start_byte : u.node.end_byte].decode("utf-8", "replace")
            refs = [[n, r] for n, r in u.calls]
            names = list(dict.fromkeys(n for n, _ in u.calls))
            functions.append(
                ParsedFunction(
                    id=function_id(file_path, u.qname, ordinal),
                    file_path=file_path,
                    language=language,
                    function_name=u.name,
                    start_line=head.start_point[0] + 1,
                    end_line=u.node.end_point[0] + 1,
                    source_text=body,
                    calls=names,
                    imports=imports,
                    content_hash=content_hash(body),
                    qualified_name=u.qname,
                    class_name=u.class_name,
                    call_refs=refs,
                    class_bases=_ancestors(u.bases, file_bases),
                    bare_classes=bare_classes,
                    module_vars=module_vars,
                    value_refs=value_refs,
                    decorators=decorators,
                    decorator_line=decorator_line,
                    sql_consts=[n for n in sql_names if n in body],
                    stub_words=stub_words.pop(u.qname, 0),
                    public_name=u.public_qname if u.public_qname != u.qname else "",
                )
            )
        return functions

    def module_bindings(self, file_path: str, source: str) -> Module:
        """Assignments outside function bodies, every name mentioned, and what did not parse.

        Lines are 1-based; every list is empty when the language has no grammar.
        """
        language = detect_language(file_path)
        grammar = "tsx" if file_path.lower().endswith(".tsx") else language
        if grammar is None or language is None:
            return Module([], [], [], [])
        parser = self._parser_for(grammar)
        funcs = _CFGS[language].funcs
        found: list[Binding] = []
        mentions: list[tuple[int, str]] = []
        bare: list[tuple[int, str]] = []  # without the `b` of `a.b`
        # (node, inside a function, names read by the enclosing bindings)
        root = parser.parse(source.encode("utf-8", "replace")).root_node
        todo: list[tuple[Any, bool, list[set[str]]]] = [(root, False, [])]
        while todo:
            node, local, reads = todo.pop()
            if node.type in _REFERENCE_NODES:
                text = _node_text(node)
                if not _is_member_name(node):
                    bare.append((node.start_point[0] + 1, text))
                mentions.append((node.start_point[0] + 1, text))
                for r in reads:
                    r.add(text)
            field_name = None if local else _BINDINGS.get(node.type)
            if field_name:
                target = node.child_by_field_name(field_name)
                value = node.child_by_field_name("value") or node.child_by_field_name("right")
                if target is not None and (value is None or value.type not in funcs):
                    used: set[str] = set()
                    found.append(
                        Binding(
                            _bound_names(target),
                            node.start_point[0] + 1,
                            _last_line(node),
                            used,
                            _code_tokens(node),
                        )
                    )
                    reads = [*reads, used]
            local = local or node.type in funcs
            todo.extend((c, local, reads) for c in node.named_children)
        return Module(found, mentions, bare, _error_lines(root))


# Recovery for what neither C grammar can parse: an unexpanded macro, or an `else` cut off from its
# `if` by a directive. Candidates are lexical; the tree decides which of them sit in broken code.
_C_ARGS = rb"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
_C_GAP = rb"(?>\s|//[^\n]*|/\*(?:[^*]|\*(?!/))*\*/)*"
# `name(..)` directly followed by another word (never valid C), or a column-0 `name(..);`
_C_CALL = re.compile(
    rb"\b([A-Za-z_]\w*)[ \t]*"
    + _C_ARGS
    + rb"(?:(?="
    + _C_GAP
    + rb"(?!(?:override|final|noexcept|__attribute__|const\s*[{;=])\b)[A-Za-z_])"
    + rb"|(?P<semi>[ \t]*;)(?="
    + _C_GAP
    + rb"[A-Za-z_]))"
)
# `MACRO switch (..)`: a bare macro in front of a statement
_C_BARE = re.compile(rb"\b([A-Za-z_]\w*)\b(?=" + _C_GAP + rb"(?:if|switch|for|while|return)\b)")
_C_ORPHAN_ELSE = re.compile(rb"^[ \t]*#(?:[^\n]*\\\r?\n)*[^\n]*\n" + _C_GAP + rb"(else)\b", re.M)
# `f(x) __releases(l) {`: an annotation between a real definition and its body
_C_ANNOTATION = re.compile(_C_GAP + rb"[A-Za-z_]\w*(?:[ \t]*" + _C_ARGS + rb")?" + _C_GAP + rb"\{")
# a directive that cuts a construct in two (`if (a\n#if X\n && b\n#endif\n )`, two `while` headers
# for one body): without the directive lines both arms often parse, and no call is lost
_C_DIRECTIVE = re.compile(
    rb"^[ \t]*(#[ \t]*(?:if|ifdef|ifndef|elif|else|endif)\b" rb"(?:[^\n]*\\\r?\n)*[^\n]*)",
    re.M,
)
# the `__cplusplus` arm of a conditional (without nested ones): not code in a C translation unit
_C_CPLUSPLUS = re.compile(
    rb"^[ \t]*#[ \t]*(?:ifdef|if[ \t]+defined[ \t]*\(?)[ \t]*__cplusplus\b[ \t)]*\r?\n"
    rb"(?:(?![ \t]*#)[^\n]*\n)*?(?=[ \t]*#[ \t]*(?:else|endif)\b)",
    re.M,
)
# `MACRO(x)\n if (..)` in a body lacks its `;` (read as a function `if`): one goes into a space
_C_SEMI = re.compile(
    rb"\b([A-Za-z_]\w*)[ \t]*"
    + _C_ARGS
    + rb"(?="
    + _C_GAP
    + rb"(?:if|switch|for|while|return|do)\b)"
)
# `#ifdef` choosing between two function heads for one body: only the first arm can stay
_C_HEAD_ARM = rb"(?!(?:if|for|while|switch|else|return|do)\b)[A-Za-z_][^#;{}]*\)[ \t]*\r?\n"
_C_TWO_HEADS = re.compile(
    rb"^([ \t]*#[ \t]*if[^\n]*\n)(" + _C_HEAD_ARM + rb")"
    rb"((?:[ \t]*#[ \t]*el(?:se|if)\b[^\n]*\n" + _C_HEAD_ARM + rb")+[ \t]*#[ \t]*endif\b[^\n]*)"
    rb"(?=\s*\{)",
    re.M,
)
_C_WORDS = frozenset(
    {b"if", b"else", b"for", b"while", b"do", b"switch", b"return", b"case", b"goto", b"sizeof"}
)
_C_COMMENT = re.compile(rb"//[^\n]*|/\*.*?\*/", re.S)
# comments and literals: candidates are searched with these blanked
_C_NOISE = re.compile(_C_COMMENT.pattern + rb"""|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'""", re.S)
# the header of a macro-defined function body: `NAME(..)` at column 0, right before its `{`
_C_HEAD = re.compile(rb"^([A-Za-z_]\w*)[ \t]*" + _C_ARGS + rb"\s*\Z", re.M)


# ERROR / MISSING nodes and three error-free misparses: `MACRO(a) type name(b)`, a function inside
# a block, and a statement keyword as a function name (`MACRO\n switch (x) {`)
_C_BROKEN_Q = (
    "[(ERROR) (MISSING) (function_declarator (call_expression))] @e "
    "(compound_statement (function_definition) @e) "
    '((function_declarator (identifier) @e) (#match? @e "^(if|for|while|switch|return)$")) '
    "(function_definition declarator: (function_declarator declarator: (identifier) @n)) "
    "(function_definition declarator: (pointer_declarator declarator: "
    "(function_declarator declarator: (identifier) @n)))"
)
# a column-0 `}` with unindented code after it ends a top-level construct: the unit of recovery
# (an indented next line means the brace only closed a block inside a function)
_C_CHUNK_END = re.compile(rb"^\}[^\n]*\n(?=(?:[ \t]*\r?\n)*(?![ \t]))", re.M)


def _spaces(m: re.Match[bytes]) -> bytes:
    """The match blanked, newlines kept, so byte offsets and line numbers survive."""
    return re.sub(rb"[^\r\n]", b" ", m.group())


def _first_head(m: re.Match[bytes]) -> bytes:
    """A `_C_TWO_HEADS` match with everything but the first head blanked."""
    opening, rest = (re.sub(rb"[^\r\n]", b" ", m[i]) for i in (1, 3))
    return opening + m[2] + rest


def _is_definition_name(leaf: Any) -> bool:
    """Is this the name of a function the parser already found (`f(x) __releases(l) {`)?"""
    node = leaf.parent
    if node is None or node.type != "function_declarator":
        return False
    params = node.child_by_field_name("parameters")
    if params is not None and params.has_error:  # `PRINTF(5, 6) name(..)`: not a parameter list
        return False
    while node is not None and node.type.endswith("declarator"):
        node = node.parent
    return node is not None and node.type == "function_definition"


@cache
def _broken_query(language: Any) -> Any:
    """`_C_BROKEN_Q` compiled once per grammar (compiling costs more than running it)."""
    from tree_sitter import Query

    return Query(language, _C_BROKEN_Q)


def _recover_c(parser: Any, data: bytes, tree: Any) -> list[tuple[int, int, Any]]:
    """(start, end, tree) for each broken top-level chunk that reads better on its own.

    Only that chunk is parsed (`included_ranges`, so offsets stay those of the file), with what the
    grammar cannot read blanked: the cost follows the broken code, not the file size.
    """
    from tree_sitter import Parser, QueryCursor

    cursor = QueryCursor(_broken_query(parser.language))
    found = cursor.captures(tree.root_node)
    broken = found.get("e", [])
    if not broken:
        return []
    ends = [m.end() for m in _C_CHUNK_END.finditer(data)]
    hurt: set[int] = set()  # chunks an error node touches
    for node in broken:
        first = bisect_right(ends, node.start_byte)
        hurt.update(range(first, bisect_right(ends, max(node.start_byte, node.end_byte - 1)) + 1))
    # a broken construct running over a chunk boundary swallows its neighbours' functions
    crossed: set[int] = set()
    for node in tree.root_node.children if tree.root_node.type == "translation_unit" else []:
        if node.has_error:
            first_i = bisect_right(ends, node.start_byte)
            last_i = bisect_right(ends, max(node.start_byte, node.end_byte - 1))
            if first_i != last_i:
                crossed.update(range(first_i, last_i + 1))
    hurt |= crossed
    spans = [(ends[i - 1] if i else 0, ends[i] if i < len(ends) else len(data), i) for i in hurt]
    spans = sorted(x for x in spans if x[0] < x[1])
    code = bytearray(data)
    for lo, hi, _ in spans:
        code[lo:hi] = _C_NOISE.sub(_spaces, data[lo:hi])
    chunks: dict[int, list[tuple[re.Pattern[bytes], re.Match[bytes]]]] = {}
    for rx in (_C_DIRECTIVE, _C_ORPHAN_ELSE, _C_SEMI, _C_CALL, _C_BARE):
        for m in (m for lo, hi, _ in spans for m in rx.finditer(code, lo, hi)):
            if rx in (_C_SEMI, _C_CALL, _C_BARE):
                line = data.rfind(b"\n", 0, m.start(1)) + 1
                if m.group(1) in _C_WORDS or data[line : m.start(1)].lstrip().startswith(b"#"):
                    continue
            if (
                rx is _C_CALL
                and m.group("semi")
                and data[max(0, m.start() - 1) : m.start()] not in (b"", b"\n")
            ):
                continue  # `name(..);` is a candidate only at column 0: elsewhere it is a call
            chunks.setdefault(bisect_right(ends, m.start(1)), []).append((rx, m))
    faults = sorted(n.start_byte for n in broken)
    seen = sorted(found.get("n", []), key=lambda n: n.start_byte)
    starts = [n.start_byte for n in seen]
    out: list[tuple[int, int, Any]] = []
    alone = Parser(parser.language)
    row, at = 0, 0
    for lo, hi, i in spans:
        candidates = chunks.get(i, [])
        if not candidates and i not in crossed:
            continue
        row, at = row + data.count(b"\n", at, lo), lo
        alone.included_ranges = [_range(data, lo, hi, row)]
        # functions the whole-file parse finds here: none may get lost
        known = {n.text or b"" for n in seen[bisect_left(starts, lo) : bisect_left(starts, hi)]}
        # a whole-file parse that did not collapse already says what is wrong in this chunk
        errors = bisect_left(faults, hi) - bisect_left(faults, lo)
        alone_only = i in crossed or tree.root_node.type == "ERROR"
        baseline = None if alone_only else (tree, errors)
        better = _recover_chunk(alone, cursor, data, candidates, known, baseline, i in crossed)
        if better is not None:
            out.append((lo, hi, better))
    return out


def _range(data: bytes, lo: int, hi: int, row: int) -> Any:
    """tree-sitter range of the whole lines `data[lo:hi]`, `row` being the line of `lo`."""
    from tree_sitter import Range

    last = data.rfind(b"\n", lo, hi)
    end = (row + data.count(b"\n", lo, hi), hi - (last + 1 if last >= 0 else lo))
    return Range((row, 0), end, lo, hi)


def _recover_chunk(
    parser: Any,
    cursor: Any,
    data: bytes,
    candidates: list[tuple[re.Pattern[bytes], re.Match[bytes]]],
    known: set[bytes],
    first: tuple[Any, int] | None,
    crossed: bool,
) -> Any:
    """A tree of the parser's chunk with fewer errors than it has on its own, else None.

    Delta debugging: all candidates at once (one parse in the usual case), and only when that
    fails, halves of them, so a bad candidate cannot veto the others.
    """

    def judge(tree: Any) -> tuple[int, set[bytes]]:
        got = cursor.captures(tree.root_node)
        return len(got.get("e", [])), {n.text or b"" for n in got.get("n", [])}

    if first:
        tree, before = first
        names = known
    else:
        tree = parser.parse(data)
        before, names = judge(tree)
        if not before:
            # fine on its own: a neighbour caused the errors, which may have hidden functions too
            return tree if crossed or names != known else None
    macros = {m.group(1) for rx, m in candidates if rx is _C_CALL}
    declared = (known | names) - macros - _C_WORDS  # a `MACRO(..)` "definition" is no function
    # read alone it is the better view when it finds more, or the other one runs past the chunk
    fallback = not first and declared <= names and (crossed or bool(names - known))
    found = [(rx, s) for rx, m in candidates if (s := _eligible(tree, data, rx, m))]
    if not found:
        return tree if fallback else None
    buf = bytearray(data)
    best, best_tree = before, tree

    def attempt(batch: list[tuple[re.Pattern[bytes], tuple[int, int]]], strict: bool) -> None:
        nonlocal best, best_tree
        if not best or not batch:
            return
        saved = [(a, bytes(buf[a:b])) for _, (a, b) in batch]
        for rx, (a, b) in batch:
            buf[a:b] = b";" if rx is _C_SEMI else re.sub(rb"[^\r\n]", b" ", bytes(buf[a:b]))
        new = parser.parse(bytes(buf))
        errors, new_names = judge(new)
        if errors < best + (not strict) and declared <= new_names:
            best, best_tree = errors, new
            return
        for a, old in reversed(saved):
            buf[a : a + len(old)] = old
        if len(batch) == 1:
            return
        # an `#if` and its `#endif` only parse together: keep the directives in one half
        half = [c for c in batch if c[0] is _C_DIRECTIVE]
        rest = [c for c in batch if c[0] is not _C_DIRECTIVE]
        if not half or not rest:
            half, rest = batch[: len(batch) // 2], batch[len(batch) // 2 :]
        attempt(half, False)
        attempt(rest, False)

    attempt(found, True)
    if best < before:
        return best_tree
    return tree if fallback else None


def _eligible(
    tree: Any, data: bytes, rx: re.Pattern[bytes], m: re.Match[bytes]
) -> tuple[int, int] | None:
    """The range candidate `m` would blank, or None if the tree says it is not ours."""
    a, b = m.span(0 if rx is _C_CALL else 1)
    leaf = node = tree.root_node.descendant_for_byte_range(m.start(1), m.end(1))
    if rx is not _C_DIRECTIVE and not (leaf.type.endswith("identifier") or leaf.type == "else"):
        return None  # macro body
    if rx is _C_SEMI:
        gap = re.compile(rb"[ \t]").search(data, b)  # a space: line numbers stay
        while node is not None and node.type != "compound_statement":
            node = node.parent
        return (gap.start(), gap.end()) if node is not None and gap else None
    if rx is _C_CALL:
        while node is not None and node.type != "compound_statement":
            node = node.parent
        if node is not None:
            return None  # real calls in bodies are never blanked
        if _C_ANNOTATION.match(data, b) and _is_definition_name(leaf):
            return None  # nor is a real definition
    return a, b


# ── tree-sitter helpers (module level: pure functions of node + text getter) ──
def _func_info(node: Any, language: str, text: Any) -> tuple[str, str] | None:
    """Return (function name, receiver/qualifier or "") or None if node is not a named unit."""
    t = node.type
    if language == "c" and t == "compound_statement":
        return None  # a macro body without a recognisable header (see _c_macro_head)
    if language in ("c", "cpp"):
        d = node.child_by_field_name("declarator")
        while d is not None and d.type != "function_declarator":
            nxt = d.child_by_field_name("declarator")
            if nxt is None:
                nxt = next(
                    (
                        c
                        for c in d.named_children
                        if c.type.endswith("_declarator") or c.type == "function_declarator"
                    ),
                    None,
                )
            d = nxt
        if d is None:
            return None
        nm = d.child_by_field_name("declarator")
        if nm is None:
            return None
        full = text(nm).replace("::", ".")
        if nm.type == "template_function" or "<" in full and nm.type != "operator_name":
            full = re.sub(r"<[^<>]*>", "", full)
        if "." in full and nm.type != "operator_name":
            prefix, _, name = full.rpartition(".")
            return (name, prefix) if name else None
        return (full, "") if full else None
    if language == "go":
        name_n = node.child_by_field_name("name")
        if name_n is None:
            return None
        recv = ""
        if t == "method_declaration":
            r = node.child_by_field_name("receiver")
            if r is not None:
                m = re.search(
                    r"\*?\s*([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\)?\s*$", text(r).strip("() \n")
                )
                recv = m.group(1) if m else ""
        return text(name_n), recv
    if t == "lambda":  # python: only `NAME = lambda ...` at module level is a named helper
        nm = _module_lambda_name(node, text)
        return (nm, "") if nm else None
    name_n = node.child_by_field_name("name")
    if name_n is not None:
        return text(name_n), ""
    if language in ("javascript", "typescript") and t in (
        "arrow_function",
        "function_expression",
        "function",
        "generator_function",
    ):
        nm = _assigned_name(node, text)
        return (nm, "") if nm else None
    return None


class _MacroHead(NamedTuple):
    start_byte: int
    start_point: tuple[int, int]
    text: str


def _c_macro_head(node: Any, data: bytes) -> _MacroHead | None:
    """The `MACRO(a, b)` header of a file-scope C macro definition body, else None.

    The C grammar has no implicit-type functions, so `TRACEPOINT_PROBE(a, b) { .. }` parses as a
    bare block after a call (or after recovery debris): the header is read from the source.
    """
    if node.type != "compound_statement":
        return None
    lo = max(0, node.start_byte - 600)
    raw = data[lo : node.start_byte]
    window = _C_COMMENT.sub(_spaces, raw)
    m = _C_HEAD.search(window)
    if m is None or m.group(1) in _C_WORDS:
        return None
    before = window[: m.start()].rstrip()
    last = before.rsplit(b"\n", 1)[-1].lstrip()
    if before and not before.endswith((b";", b"}", b")")) and not last.startswith(b"#"):
        return None  # a name after its return type, or K&R parameters
    line = node.start_point[0] - raw[m.start() :].count(b"\n")
    header = window[m.start() :].decode("utf-8", "replace")
    return _MacroHead(lo + m.start(), (line, 0), " ".join(header.split())[:120])


def _module_lambda_name(node: Any, text: Any) -> str:
    """Name of a module-level `FETCH = lambda u: ..` (or tuple-assigned) lambda, else ''."""
    p, idx, cur = node.parent, -1, node
    while p is not None and p.type == "parenthesized_expression":  # k = (lambda u: ..)
        cur, p = p, p.parent
    if p is not None and p.type in ("expression_list", "tuple"):  # A, F = 1, lambda u: ..
        idx = next(i for i, c in enumerate(p.named_children) if c.id == cur.id)
        p = p.parent
    stmt = p.parent if p is not None and p.type == "assignment" else None
    if stmt is None or stmt.type != "expression_statement" or stmt.parent is None:
        return ""
    if stmt.parent.type != "module":
        return ""
    left = p.child_by_field_name("left")
    if left is not None and idx >= 0:  # `x = 1, lambda u: u` binds a tuple to x: no name
        kids = left.named_children if left.type in ("pattern_list", "tuple_pattern") else []
        left = kids[idx] if idx < len(kids) else None
    return str(text(left)) if left is not None and left.type == "identifier" else ""


_ROUTE_VERBS = frozenset({"get", "post", "put", "delete", "patch", "all", "options", "head"})
# HTTP *clients* share the verbs: `$.get(url, (data, status) => ..)` is a callback, not a route.
_HTTP_CLIENTS = frozenset(
    {"$", "jQuery", "axios", "request", "superagent", "needle", "got", "http", "https"}
)


_KOA_ROUTER = re.compile(r"(?i)(?:router|app|api|routes?)$")


def _route_call(node: Any, text: Any) -> tuple[str, str, str] | None:
    """(callee, VERB, path) for an inline route handler: ``app.get('/x', (req, res) => ..)``."""
    args = node.parent
    call = args.parent if args is not None and args.type == "arguments" else None
    if call is None or call.type != "call_expression":
        return None
    fn = call.child_by_field_name("function")
    prop = fn.child_by_field_name("property") if fn is not None else None
    first = args.named_children[0] if args.named_children else None
    if (
        fn is None
        or fn.type != "member_expression"
        or prop is None
        or text(prop) not in _ROUTE_VERBS
        or text(fn.child_by_field_name("object") or prop) in _HTTP_CLIENTS
        or first is None
        or first.type not in ("string", "template_string")
        or first.id == node.id
    ):
        return None
    ps = node.child_by_field_name("parameters")
    one = node.child_by_field_name("parameter")  # `async ctx => ..` (no parentheses)
    params = ps.named_children if ps is not None else [one] if one is not None else []
    names = [text(p.child_by_field_name("pattern") or p) for p in params]  # `ctx: Context`
    obj = fn.child_by_field_name("object")
    koa = names == ["ctx"] and obj is not None and _KOA_ROUTER.search(str(text(obj)))
    if len(params) < 2 and not koa:
        return None  # a handler takes (req, res): `cache.get('k', () => 1)` is not a route
    return str(text(fn)), str(text(prop)).upper(), str(text(first))[1:-1]


def _binding_site(node: Any) -> Any:
    """The node that binds an anonymous function, past wrappers such as `useCallback(..)`."""
    p = node.parent
    if p is not None and p.type == "arguments":  # const f = useCallback(() => ..)
        call = p.parent
        if call is not None and call.type == "call_expression":
            p = call.parent
    while p is not None and p.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
    ):
        p = p.parent
    return p


def _has_literal_key(node: Any) -> bool:
    """Is this JS function named by a string, number or computed key (not an identifier)?"""
    key = node.child_by_field_name("name")
    bound = _binding_site(node) if key is None else None
    if bound is not None and bound.type in ("pair", "field_definition", "public_field_definition"):
        for field_name in ("key", "property", "name"):
            key = key or bound.child_by_field_name(field_name)
    literal = ("string", "number", "template_string", "computed_property_name")
    return key is not None and key.type in literal


def _assigned_name(node: Any, text: Any) -> str:
    """Name a JS/TS anonymous function receives from its binding site, else ''."""
    if route := _route_call(node, text):
        return f"{route[1]} {route[2]}"  # inline route handler: `GET /users/:id`
    p = _binding_site(node)
    if p is None:
        return ""
    t = p.type
    if t == "variable_declarator":
        n = p.child_by_field_name("name")
        return text(n) if n is not None and n.type == "identifier" else ""
    if t == "assignment_expression":
        left = p.child_by_field_name("left")
        if left is None:
            return ""
        if left.type == "identifier":
            return str(text(left))
        if left.type == "member_expression":
            prop = left.child_by_field_name("property")
            return text(prop) if prop is not None else ""
        return ""
    if t == "pair":
        k = p.child_by_field_name("key")
        return text(k).strip("'\"") if k is not None else ""
    if t in ("field_definition", "public_field_definition"):
        k = p.child_by_field_name("property") or p.child_by_field_name("name")
        return text(k) if k is not None else ""
    return ""


# the names `cli.is_test_path` and `insights._is_test_file` accept, so these units count as tests
_JS_TEST_FILE = re.compile(r"\.(test|spec)\.([cm]?[jt]s|[jt]sx)$")
_JS_HOOKS = frozenset({"beforeEach", "afterEach", "beforeAll", "afterAll"})
# Mocha TDD: everyday names, so hooks only when called directly in a `suite` callback
_JS_TDD_HOOKS = frozenset({"setup", "teardown", "suiteSetup", "suiteTeardown"})
_JS_TEST_MODIFIERS = frozenset(
    {"each", "only", "skip", "concurrent", "sequential", "todo", "failing", "fails", "skipIf",
     "runIf", "serial", "parallel", "fixme", "slow"}
)  # fmt: skip
_JS_CALLBACKS = frozenset({"arrow_function", "function_expression", "function"})
# Jest, Vitest, Playwright and Mocha spellings
_JS_SUITES = frozenset({"describe", "context", "suite", "xdescribe", "fdescribe"})
_JS_CASES = frozenset({"it", "test", "specify", "xit", "fit"})


def _js_registrar(call: Any, text: Any) -> tuple[str, list[str]] | None:
    """(root, members without modifiers) if the callee chain names a test, suite or hook."""
    fn = call.child_by_field_name("function")
    words: list[str] = []
    while fn is not None and fn.type in ("member_expression", "call_expression"):
        if fn.type == "member_expression":
            prop = fn.child_by_field_name("property")
            words.append(str(text(prop)) if prop is not None else "")
            fn = fn.child_by_field_name("object")
        else:  # `it.each(rows)("title", fn)`
            fn = fn.child_by_field_name("function")
    if fn is None or fn.type != "identifier":
        return None
    root = str(text(fn))
    rest = [w for w in reversed(words) if w not in _JS_TEST_MODIFIERS]
    if root in _JS_HOOKS or root in _JS_TDD_HOOKS and _in_suite(call, text):
        return None if rest else (root, rest)
    # `test.step(..)` and the like are ordinary calls inside a test
    known = not rest or len(rest) == 1 and (rest[0] in _JS_HOOKS or rest[0] == "describe")
    return (root, rest) if root in _JS_SUITES | _JS_CASES and known else None


def _in_suite(node: Any, text: Any) -> bool:
    """Is the nearest enclosing function the callback of a Mocha `suite(..)`?"""
    p = node.parent
    while p is not None and p.type not in _JS_FUNCS:
        p = p.parent
    args = p.parent if p is not None else None
    call = args.parent if args is not None and args.type == "arguments" else None
    if call is None or call.type != "call_expression":
        return False
    found = _js_registrar(call, text)
    return found is not None and found[0] == "suite"


def _js_is_registration(call: Any, text: Any) -> bool:
    """Is this call the framework registering a test (not a project function named `test`)?"""
    if call.type != "call_expression" or (found := _js_registrar(call, text)) is None:
        return False
    if found[0] in _JS_HOOKS | _JS_TDD_HOOKS:
        return True
    args = call.child_by_field_name("arguments")
    if args is not None and any(a.type in _JS_CALLBACKS for a in args.named_children):
        return True
    outer = call.parent
    if outer is not None and outer.type == "call_expression":  # the `it.each(rows)` of a test
        callee = outer.child_by_field_name("function")
        if callee is not None and callee.id == call.id:
            return _js_is_registration(outer, text)
    fn = call.child_by_field_name("function")
    prop = fn.child_by_field_name("property") if fn is not None else None
    if found[0].startswith("x"):  # a pending `xit("title")`
        return True
    return prop is not None and str(text(prop)) == "todo"  # `it.todo("title")`


def _js_test_name(node: Any, text: Any) -> str:
    """Unit name of a callback passed to `it`/`test`/`describe` or a hook, else ''."""
    args = node.parent
    call = args.parent if args is not None and args.type == "arguments" else None
    if call is None or call.type != "call_expression":
        return ""
    found = _js_registrar(call, text)
    if found is None:
        return ""
    root, rest = found
    if root in _JS_HOOKS | _JS_TDD_HOOKS:
        return f"hook: {root}"
    if rest and rest[0] in _JS_HOOKS:  # Playwright `test.beforeEach`
        return f"hook: {rest[0]}"
    title = next(a for a in args.named_children if a.type != "comment")
    if title.id == node.id:
        return ""
    label = str(text(title))
    if title.type in ("string", "template_string"):
        label = label[1:-1]
    kind = "describe" if root in _JS_SUITES or "describe" in rest else "test"
    return f"{kind}: {' '.join(label.split())[:120]}"


def _class_name(node: Any, language: str, text: Any) -> str | None:
    """Enclosing-type name for a class-like node (impl type for Rust)."""
    field_name = "type" if node.type == "impl_item" else "name"
    n = node.child_by_field_name(field_name)
    if n is None:
        return None
    if n.type == "generic_type":
        inner = n.child_by_field_name("type")
        n = inner if inner is not None else n
    return re.sub(r"<.*", "", text(n)).replace("::", ".")


_BASE_CLAUSES = frozenset(
    {"class_heritage", "superclass", "super_interfaces", "extends_interfaces", "base_class_clause"}
)
_BASE_LEAVES = frozenset(
    {
        "identifier", "type_identifier", "attribute", "member_expression",
        "scoped_type_identifier", "qualified_identifier", "scoped_identifier",
    }
)  # fmt: skip


def _class_bases(node: Any, text: Any, language: str = "") -> tuple[str, ...]:
    """Base class / interface / trait names of a class-like node: the last path segment, but a
    Python base as written, since the module it names decides which class that is."""
    roots = [c for c in node.children if c.type in _BASE_CLAUSES or c.type == "trait_bounds"]
    for f in ("superclasses", "trait"):  # python bases; rust `impl Trait for Type`
        r = node.child_by_field_name(f)
        if r is not None:
            roots.append(r)
    out: dict[str, None] = {}
    stack = roots[::-1]
    while stack:
        n = stack.pop()
        t = n.type
        if t in _BASE_LEAVES or (t == "generic_type" and n.child_by_field_name("type") is None):
            raw = re.sub(r"<.*", "", text(n))
            name = re.split(r"::|\.", raw.strip())[-1]
            if name.isidentifier():
                if language == "python":
                    name = raw.strip()
                out.setdefault(name)
        elif t == "generic_type":
            stack.append(n.child_by_field_name("type"))
        elif t == "subscript":
            stack.append(n.child_by_field_name("value"))
        elif t not in ("type_arguments", "template_argument_list", "keyword_argument", "call"):
            stack.extend(reversed(n.children))
    return tuple(out)


def _ancestors(bases: tuple[str, ...], known: dict[str, tuple[str, ...]]) -> list[str]:
    """The bases and their same-file ancestors in method resolution order (C3)."""

    def linear(name: str, seen: frozenset[str]) -> list[str]:
        parents = [b for b in known.get(name, ()) if b not in seen]
        return [name, *c3_merge([linear(b, seen | {name}) for b in parents], parents)]

    return c3_merge([linear(b, frozenset((b,))) for b in bases], list(bases))


def c3_merge(orders: list[list[Any]], parents: list[Any]) -> list[Any]:
    """C3 merge of the parents' linearisations. An inconsistent hierarchy (which Python would
    reject) falls back to the first candidate."""
    queues = [list(q) for q in (*orders, parents) if q]
    out: list[Any] = []
    while queues:
        head = next(
            (q[0] for q in queues if not any(q[0] in other[1:] for other in queues)),
            queues[0][0],
        )
        out.append(head)
        queues = [rest for q in queues if (rest := [x for x in q if x != head])]
    return out


def _callee(n: Any, language: str, text: Any) -> tuple[str, str] | None:
    """(callee name, receiver text) from a call's function expression."""
    t = n.type
    if t in _NAME_NODES:
        return text(n), ""
    pairs = {
        "attribute": ("object", "attribute"),
        "member_expression": ("object", "property"),
        "selector_expression": ("operand", "field"),
        "field_expression": ("argument" if language in ("c", "cpp") else "value", "field"),
        "qualified_identifier": ("scope", "name"),
        "scoped_identifier": ("path", "name"),
    }
    if t in pairs:
        recv_f, name_f = pairs[t]
        name_n, recv_n = n.child_by_field_name(name_f), n.child_by_field_name(recv_f)
        if name_n is None:
            return None
        inner = (
            _callee(name_n, language, text)
            if name_n.type not in _NAME_NODES
            else (text(name_n), "")
        )
        if inner is None:
            return None
        recv = text(recv_n)[:80].replace("::", ".") if recv_n is not None else ""
        return inner[0], recv
    if t in ("template_function", "generic_function", "template_method"):
        inner_n = n.child_by_field_name("name") or n.child_by_field_name("function")
        return _callee(inner_n, language, text) if inner_n is not None else None
    if t in ("parenthesized_expression", "await_expression", "non_null_expression"):
        return None
    return None


def _call_ref(node: Any, language: str, callee: Any) -> tuple[str, str] | None:
    """Extract (name, receiver) from a call-like node."""
    t = node.type
    if language == "java":
        if t == "method_invocation":
            name = node.child_by_field_name("name")
            obj = node.child_by_field_name("object")
            if name is None:
                return None
            recv = _node_text(obj)[:80] if obj is not None else ""
            return _node_text(name), recv
        ty = node.child_by_field_name("type")
        if ty is None:
            return None
        return re.sub(r"<.*", "", _node_text(ty)).rsplit(".", 1)[-1], "new"
    if t == "macro_type_specifier" and node.parent.type == "function_definition":
        return None  # `static STACK_OF(X) *f(..)`: the return type
    field_name = {"new_expression": "constructor", "macro_type_specifier": "name"}
    field_name["function_declarator"] = "declarator"
    f = node.child_by_field_name(field_name.get(t, "function"))
    if f is None:
        return None
    ref = callee(f)
    if ref is None:
        return None
    if t == "new_expression":
        return ref[0], "new"
    return ref  # type: ignore[no-any-return]


# Rust macros whose arguments are never evaluated (`all(..)` in `cfg!` is not a call)
_INERT_MACROS = frozenset({b"cfg", b"stringify", b"quote", b"quote_spanned"})
_RUST_FN_TRAITS = frozenset({"Fn", "FnMut", "FnOnce"})  # `impl Fn(u32)` is a type, not a call
_RUST_ATOMS = frozenset(
    {"identifier", "self", "super", "crate", "metavariable", "primitive_type",
     "integer_literal", "string_literal"}
)  # fmt: skip
_RUST_DEFINERS = frozenset({"fn", "struct", "enum", "union", "mod"})


def _macro_calls(node: Any, data: bytes) -> list[tuple[str, str]]:
    """(name, receiver) of each call shape in a Rust macro's arguments, in source order.

    The grammar leaves macro arguments as a flat `token_tree`: `ident(`, `path::ident(` and
    `.name(` (turbofish included) are read from the tokens, like the calls of ordinary code.
    """
    name = node.child_by_field_name("macro")
    if name is None or _inert(data[name.start_byte : name.end_byte]):
        return []
    out: list[tuple[int, str, str]] = []
    stack = [c for c in node.children if c.type == "token_tree"]
    while stack:
        kids = stack.pop().children
        for i, tree in enumerate(kids):
            if tree.type != "token_tree":
                continue
            prev = kids[i - 1] if i else None
            bang = kids[i - 2] if i > 1 and prev is not None and prev.type == "!" else None
            if bang is not None and _inert(data[bang.start_byte : bang.end_byte]):
                continue
            marker = kids[i - 2] if i > 1 and prev is not None and prev.type == "!" else prev
            if marker is not None and marker.type == "#" and tree.children[0].type == "[":
                continue  # `#[attr(..)]` / `#![attr(..)]`
            stack.append(tree)
            if tree.children[0].type != "(":
                continue
            j = i - 1
            if j >= 0 and kids[j].type in (">", ">>"):  # `name::<T>(`
                j = _skip_generics(kids, j) - 1
                if j < 0 or kids[j + 1].type != "<" or kids[j].type != "::":
                    continue
                j -= 1
            if j < 0 or kids[j].type != "identifier":
                continue
            if j and kids[j - 1].type in _RUST_DEFINERS | {"#"}:  # `#name(..)` interpolates
                continue
            ident = data[kids[j].start_byte : kids[j].end_byte].decode("utf-8", "replace")
            if ident in _RUST_FN_TRAITS:
                continue
            recv = ""
            if j > 1 and kids[j - 1].type in (".", "::") and _is_operand(kids[j - 2]):
                lo = kids[_chain_start(kids, j - 2)].start_byte
                raw = data[lo : kids[j - 1].start_byte].decode("utf-8", "replace").strip()
                recv = raw[:80].replace("::", ".")
            out.append((tree.start_byte, ident, recv))
    return [(n, r) for _, n, r in sorted(out)]


def _inert(macro: bytes) -> bool:
    """Are this macro's arguments not evaluated here (`quote::quote` counts as `quote`)?"""
    return macro.rsplit(b"::", 1)[-1] in _INERT_MACROS


def _is_operand(tok: Any) -> bool:
    """Can a `.` or `::` follow this token? (If not, the `::` is a leading one.)"""
    return tok.type in _RUST_ATOMS or tok.type in ("token_tree", "?", ">", ">>")


def _skip_generics(kids: list[Any], j: int) -> int:
    """Index of the `<` that opens the generic list closing at `kids[j]` (-1 if none)."""
    depth = 0
    while j >= 0:
        t = kids[j].type
        depth += {">": 1, ">>": 2, "<": -1, "<<": -2}.get(t, 0)
        if depth <= 0:
            return j
        j -= 1
    return -1


def _chain_start(kids: list[Any], j: int) -> int:
    """First token of the receiver chain that ends at `kids[j]` (`a.b(1)[0]?` , `x::Y::<T>`)."""
    while True:
        while j > 0 and (
            kids[j].type == "?"
            or kids[j].type == "token_tree"
            and kids[j].children[0].type in ("(", "[")
            and _is_operand(kids[j - 1])
        ):
            j -= 1
        if kids[j].type in (">", ">>"):
            lt = _skip_generics(kids, j)
            if lt < 0:
                return j + 1  # a comparison, then a leading `::`
            if not (lt > 1 and kids[lt - 1].type == "::" and _is_operand(kids[lt - 2])):
                return lt  # `<T as Tr>::make`
            j = lt - 2
        if j > 1 and kids[j - 1].type in (".", "::") and _is_operand(kids[j - 2]):
            j -= 2
        else:
            return j - 1 if j and kids[j - 1].type == "::" else j


def _node_text(n: Any) -> str:
    """Text of a node via tree-sitter's own buffer (used where no source getter is threaded)."""
    raw = n.text
    return raw.decode("utf-8", "replace") if raw is not None else ""


_IMPORT_NODES: dict[str, frozenset[str]] = {
    "python": frozenset({"import_statement", "import_from_statement"}),
    "javascript": frozenset({"import_statement"}),
    "typescript": frozenset({"import_statement"}),
    "go": frozenset({"import_spec"}),
    "c": frozenset({"preproc_include"}),
    "cpp": frozenset({"preproc_include"}),
    "rust": frozenset({"use_declaration"}),
    "java": frozenset({"import_declaration"}),
}


def _norm_module(path: str) -> str:
    """Normalise a path-like module spec ('../utils/x.js') to dotted form ('utils.x')."""
    p = re.sub(r"\.(?:js|jsx|ts|tsx|mjs|cjs|mts|cts|h|hpp)$", "", path.strip("'\"<> "))
    segs = [s for s in re.split(r"[/\\]", p) if s and s not in (".", "..")]
    return ".".join(segs)


def _member(module: str, name: str) -> str:
    """`module.name`, where a relative module may be only dots."""
    return f"{module}.{name}" if module.rstrip(".") else module + name


def _js_module(spec: str) -> str:
    """`_norm_module`, keeping a relative specifier's anchor as leading dots ('./a' -> '.a')."""
    parts = spec.strip("'\" ").split("/")
    level = 0
    if parts[0] in (".", ".."):
        level = 1
        while parts and parts[0] in (".", ".."):
            level += parts.pop(0) == ".."
    return "." * level + _norm_module("/".join(parts))


def _collect_imports(node: Any, language: str, text: Any, imp: dict[str, str]) -> None:
    """Record local-name -> dotted target for one import node."""
    t = node.type
    if language == "python":
        if t == "import_statement":
            for c in node.named_children:
                if c.type == "dotted_name":
                    full = text(c)
                    imp.setdefault(full, full)
                    imp.setdefault(full.split(".")[0], full.split(".")[0])
                elif c.type == "aliased_import":
                    nm, al = c.child_by_field_name("name"), c.child_by_field_name("alias")
                    if nm is not None and al is not None:
                        imp[text(al)] = text(nm)
        else:
            mod_n = node.child_by_field_name("module_name")
            mod = "".join(text(mod_n).split()) if mod_n is not None else ""  # dots: level
            if mod and any(c.type == "wildcard_import" for c in node.children):
                imp["*" + mod] = mod  # `from mod import *`: bare names may come from mod
            for c in node.children_by_field_name("name"):
                if c.type == "aliased_import":
                    nm, al = c.child_by_field_name("name"), c.child_by_field_name("alias")
                    if nm is not None and al is not None:
                        imp[text(al)] = _member(mod, text(nm))
                else:
                    nm_t = text(c)
                    imp[nm_t] = _member(mod, nm_t)
    elif language in ("javascript", "typescript"):
        src = node.child_by_field_name("source")
        if src is None:
            return
        mod = _js_module(text(src))
        for c in node.named_children:
            if c.type != "import_clause":
                continue
            for cc in c.named_children:
                if cc.type == "identifier":  # default import
                    imp[text(cc)] = mod
                elif cc.type == "namespace_import":
                    ids = [x for x in cc.named_children if x.type == "identifier"]
                    if ids:
                        imp[text(ids[-1])] = mod
                elif cc.type == "named_imports":
                    for sp in cc.named_children:
                        nm, al = sp.child_by_field_name("name"), sp.child_by_field_name("alias")
                        if nm is not None:
                            imp[text(al or nm)] = _member(mod, text(nm))
    elif language == "go":
        path_n, name_n = node.child_by_field_name("path"), node.child_by_field_name("name")
        if path_n is None:
            return
        mod = _norm_module(text(path_n))
        local = text(name_n) if name_n is not None else mod.rsplit(".", 1)[-1]
        imp[local] = mod
    elif language in ("c", "cpp"):
        p = node.child_by_field_name("path")
        if p is not None:
            mod = _norm_module(text(p))
            imp[mod.rsplit(".", 1)[-1]] = mod
    elif language == "java":
        for c in node.named_children:
            if c.type == "scoped_identifier":
                full = text(c)
                imp[full.rsplit(".", 1)[-1]] = full
    elif language == "rust":
        arg = node.child_by_field_name("argument")
        if arg is not None:
            _rust_use(arg, "", text, imp)


def _rust_use(n: Any, prefix: str, text: Any, imp: dict[str, str]) -> None:
    """Flatten a Rust use-tree into local -> dotted path entries."""
    t = n.type
    join = lambda s: f"{prefix}.{s}" if prefix else s  # noqa: E731
    if t == "scoped_identifier":
        full = join(text(n).replace("::", "."))
        imp[full.rsplit(".", 1)[-1]] = full
    elif t == "identifier":
        imp[text(n)] = join(text(n))
    elif t == "use_as_clause":
        p, al = n.child_by_field_name("path"), n.child_by_field_name("alias")
        if p is not None and al is not None:
            imp[text(al)] = join(text(p).replace("::", "."))
    elif t == "scoped_use_list":
        p, lst = n.child_by_field_name("path"), n.child_by_field_name("list")
        if lst is not None:
            new_prefix = join(text(p).replace("::", ".")) if p is not None else prefix
            for c in lst.named_children:
                _rust_use(c, new_prefix, text, imp)
    elif t == "use_list":
        for c in n.named_children:
            _rust_use(c, prefix, text, imp)


def _collect_require(node: Any, text: Any, imp: dict[str, str]) -> None:
    """`const x = require('m')` / `const {a, b: c} = require('m')`."""
    val, name = node.child_by_field_name("value"), node.child_by_field_name("name")
    if val is None or name is None or val.type != "call_expression":
        return
    fn = val.child_by_field_name("function")
    args = val.child_by_field_name("arguments")
    if fn is None or text(fn) != "require" or args is None or not args.named_children:
        return
    mod = _js_module(text(args.named_children[0]))
    if name.type == "identifier":
        imp[text(name)] = mod
    elif name.type == "object_pattern":
        for c in name.named_children:
            if c.type == "shorthand_property_identifier_pattern":
                imp[text(c)] = _member(mod, text(c))
            elif c.type == "pair_pattern":
                k, v = c.child_by_field_name("key"), c.child_by_field_name("value")
                if k is not None and v is not None:
                    imp[text(v)] = _member(mod, text(k))


# Module-level singleton used by the service layer.
_parser: ASTParser | None = None


def get_parser() -> ASTParser:
    """Process-wide parser instance."""
    global _parser
    if _parser is None:
        _parser = ASTParser()
    return _parser


# Comments a compiler, test runner or checker obeys, so editing one changes behaviour.
# Pragmas may sit anywhere in a comment; directives open it.
_PRAGMA = re.compile(
    rb"eslint|pylint:|\bnoqa\b|type:\s*ignore|@ts-(?:ignore|expect-error|nocheck|check)"
    rb"|@(?:jest|vitest)-environment"
)
_DIRECTIVES: dict[str, re.Pattern[bytes]] = {
    "go": re.compile(rb"//go:|// \+build|//export "),
    "rust": re.compile(rb"///|//!|/\*\*|/\*!"),  # doc comments hold doctests
    "javascript": re.compile(rb"///\s*<"),  # /// <reference ...>
    "typescript": re.compile(rb"///\s*<"),
    "python": re.compile(rb"#!"),
}
_CODING_COOKIE = re.compile(rb"coding[:=]\s*[-\w.]+")  # Python: first two lines only


def _steers_tools(comment: bytes, language: str, row: int) -> bool:
    directive = _DIRECTIVES.get(language)
    if (directive and directive.match(comment)) or _PRAGMA.search(comment):
        return True
    return language == "python" and row < 2 and _CODING_COOKIE.search(comment) is not None


def code_lines(file_path: str, source: str) -> dict[int, str] | None:
    """Lines (1-based) holding code, with prose comments removed; None if unparsable.

    Comment spans come from the syntax tree, never from how a line starts. Blank lines inside a
    string literal are code.
    """
    language = detect_language(file_path)
    if language is None:
        return None
    grammar = "tsx" if file_path.lower().endswith(".tsx") else language
    parser = get_parser()._parser_for(grammar)
    if parser is None:
        return None
    data = source.encode("utf-8", "replace")
    out = bytearray(data)
    # cgo compiles the comment above `import "C"`, so in such a file every comment counts
    cgo = language == "go" and re.search(rb'(?m)^\s*(?:import\s+)?"C"', data) is not None
    in_string: set[int] = set()
    stack = [parser.parse(data).root_node]
    while stack:
        node = stack.pop()
        span = slice(node.start_byte, node.end_byte)
        if "comment" in node.type:
            if not cgo and not _steers_tools(data[span], language, node.start_point[0]):
                out[span] = re.sub(rb"[^\n]", b" ", data[span])
        elif "string" in node.type:
            in_string.update(range(node.start_point[0] + 1, node.end_point[0] + 2))
        else:
            stack.extend(node.children)
    return {
        i: line.rstrip().decode("utf-8", "replace")
        for i, line in enumerate(bytes(out).split(b"\n"), 1)
        if line.strip() or i in in_string
    }


# ── File discovery (kept here so the CLI never imports the server stack) ──
# Directories that hold dependencies, build output, or caches — never source.
IGNORE_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        "dist",
        "build",
        "out",
        "bin",
        "obj",
        ".next",
        ".nuxt",
        ".output",
        "target",
        "vendor",
        "site-packages",
        ".axiom",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".turbo",
        ".cache",
        "coverage",
        "htmlcov",
        ".gradle",
        ".idea",
        ".vscode-test",
    }
)


_JS_TS_EXT = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts")


def _read_head(path: Path | str, within: ProjectDir | None = None) -> str:
    """First 4096 characters of a file ('' when unreadable).

    With `within`, `path` is relative to that project root and the open is confined to it.
    """
    try:
        source = within.open(str(path)) if within else path
        with open(source, encoding="utf-8", errors="ignore") as fh:
            return fh.read(4096)
    except OSError:
        return ""


def looks_generated(path: Path, head: str | None = None) -> bool:
    """True for *.min.*/bundle names, or (JS/TS only) a >2000-char line in the first 4 KB."""
    name = path.name.lower()
    if ".min." in name or name.endswith((".bundle.js", ".bundle.ts", "-min.js")):
        return True
    if path.suffix.lower() not in _JS_TS_EXT:  # long literal lines are normal in .py/.go/...
        return False
    if head is None:
        head = _read_head(path)
    return any(len(line) > 2000 for line in head.split("\n"))


_SQL_CONST = re.compile(
    r"""^([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*[rR]?(?:\"\"\"|\'\'\'|["'])(?=(?P<v>(?s:.){0,240}))""",
    re.M,
)
_SQL_START = re.compile(
    r"(?is)\s*(?:select\b.{0,2000}?\bfrom\b|update\s+\S+\s+set\b"
    r"|insert\s+(?:or\s+\w+\s+)?into\s+\S+|delete\s+from\s+\S+)"
)


def _sql_constants(source: str) -> list[str]:
    """Names of module-level assignments whose string value reads as SQL (`Q = "SELECT ..."`)."""
    if not re.search(r"(?i)select|update|insert|delete", source):
        return []
    return [m[1] for m in _SQL_CONST.finditer(source) if _SQL_START.match(m["v"])]


_MODULE_VAR = re.compile(
    r"^([A-Za-z_]\w*)[ \t]*(?::[ \t]*([\w.\[\] |\"']+?))?[ \t]*(?:=[ \t]*([A-Za-z_][\w.]*)\(|=|$)",
    re.M,
)


# `class C:`, a field `x: T` or `x = Thing(..)` of its body, or any other module-level statement
_CLASS_FIELD = re.compile(
    r"^(?:class[ \t]+(\w+)|    ([A-Za-z_]\w*)[ \t]*"
    r"(?::[ \t]*([\w.\[\], |\"']+?)[ \t]*(?:[=#].*)?$|=[ \t]*([A-Za-z_][\w.]*)(?:\[[^\n()]*\])?\()"
    r"|([^\s#)\]}]))",
    re.M,
)
_CLASS_NAME = re.compile(r"\b_*[A-Z]")
_VALUE_REF = re.compile(
    r"^(?:class[ \t]+(\w+)|(?:    )?([A-Za-z_]\w*)[ \t]*(?::[^=\n]+)?=[ \t]*"
    r"(?:([A-Za-z_][\w.]*)[ \t]*(?:#.*)?$|(?=[\[({]))|(?=\S))",
    re.M,
)


# `HANDLERS = {`, `RULES = [` at module level or in a class body, to the bracket that closes it
_DISPLAY = re.compile(
    r"(?P<inner>    )?[A-Za-z_]\w*[ \t]*(?::[^=\n]+)?=[ \t]*"
    r"(?P<shown>[\[({](?:[^\n]*[\])}](?=[ \t]*(?:#.*)?$)"
    r"|[^\n]*(?:\n(?!(?(inner)[ ]{0,4}|)\S).*)*\n(?(inner)    |)[\])}]))",
    re.M,
)


def _display_refs(text: str) -> str:
    """The dotted names a dict, list, tuple or set display holds, separated by spaces."""
    try:
        todo: list[ast.AST] = [ast.parse(text, mode="eval").body]
    except (SyntaxError, ValueError, RecursionError):
        return ""
    found: dict[str, None] = {}
    while todo:
        node = todo.pop(0)
        if isinstance(node, ast.Dict):
            todo += node.values
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            todo += node.elts
        elif isinstance(node, (ast.Name, ast.Attribute)):
            found[ast.unparse(node)] = None
    return " ".join(name for name in found if re.fullmatch(r"[A-Za-z_][\w.]*", name))


def _value_refs(source: str) -> dict[str, str]:
    """`x = y` at module level and `x = y` in the body of a module-level class (`Cls.x`). A
    display names everything it holds: `X = {"a": f, "b": g}` is "f g"."""
    out: dict[str, str] = {}
    cls = ""
    for m in _VALUE_REF.finditer(source):
        name, target, value = m.groups()
        if name:
            cls = name
        elif target is None:
            cls = ""  # any other module-level statement ends the class body
        elif value is None:
            shown = _DISPLAY.match(source, m.start())
            value = _display_refs(shown["shown"]) if shown else ""
            owner = cls + "." if source.startswith("    ", m.start()) else ""
            if value and owner != ".":
                out[owner + target] = value
            cls = cls if owner else ""
        elif value not in ("None", "True", "False"):
            indented = source.startswith("    ", m.start())
            if not indented:
                out[target] = value
                cls = ""
            elif cls:
                out[f"{cls}.{target}"] = value
    return out


# A `def` whose first statement, after comments and a docstring, does nothing. Anchored at the
# signature: `except: pass` further down is not an abstract body. (A regex: parsing each
# candidate with `ast` cost 2% of a whole run.)
_STUB_RE = re.compile(
    r"\A(?:[ \t]*(?:@(?:[^\n(]|\((?:[^()]++|\((?:[^()]++|\([^()]*+\))*+\))*+\))*+|#[^\n]*+)?\n)*+"
    r"[ \t]*(?:async[ \t]+)?def\s+\w+\s*(?:\[[^\]]*+\])?"
    r"\((?:[^()]++|\((?:[^()]++|\([^()]*+\))*+\))*+\)(?:\s*->[^:]*+)?:"
    r"(?:\s|#[^\n]*+)*+"
    r"(?:[rRuU]?(?:\"\"\"(?:[^\"]|\"(?!\"\"))*+\"\"\"|'''(?:[^']|'(?!''))*+'''|\"[^\"\n]*+\"|'[^'\n]*+')"
    r"(?:\s|;|#[^\n]*+)*+)?+"
    r"(?:pass\b|\.\.\.|raise\s+NotImplementedError\b)",
)


def is_stub(f: ParsedFunction) -> bool:
    """`f` is abstract: decorated so, or its first statement after the docstring is `pass`,
    `...` or `raise NotImplementedError`."""
    if any("abstractmethod" in d for d in f.decorators):
        return True
    return bool(_STUB_RE.search(f.source_text))


# `X: TypeAlias = A | B`, also under `if TYPE_CHECKING:`
_TYPE_ALIAS = re.compile(
    r"^[ \t]*([A-Za-z_]\w*)[ \t]*:[ \t]*(?:\w+\.)?TypeAlias[ \t]*=[ \t]*([^#\n]+)", re.M
)


def _module_vars(source: str) -> dict[str, str]:
    """Top-level `x = f(..)` / `x: T` of a Python module: x -> "f()" or "T", and the
    fields `x: T` and `x = Thing(..)` of its classes as `Cls.x`. A name bound two
    different ways is left out. A type alias is "=" and what it names."""
    found: dict[str, set[str]] = {}
    for m in _MODULE_VAR.finditer(source):
        name, annotation, callee = m.groups()
        if annotation or callee:
            found.setdefault(name, set()).add(annotation or f"{callee}()")
    cls = ""
    for m in _CLASS_FIELD.finditer(source):
        owner, name, annotation, callee, _ = m.groups()
        if owner or not name:
            cls = owner or ""  # any other module-level statement ends the class body
        elif cls and _CLASS_NAME.search(annotation or callee):  # `n: int` types no receiver
            found.setdefault(f"{cls}.{name}", set()).add(annotation or f"{callee}()")
    for name, named in _TYPE_ALIAS.findall(source):
        found[name] = {"=" + named.strip().strip("\"'")}
    return {name: kinds.pop() for name, kinds in found.items() if len(kinds) == 1}


_DECORATOR_NODES = frozenset({"decorator", "attribute_item", "annotation", "marker_annotation"})


def _decorators(node: Any, data: bytes) -> tuple[list[str], int]:
    """Decorators, attributes or annotations of a function and the line of the first one (0: none).

    Python wraps the function in a decorated_definition; JS and Java put them inside the node; TS
    and Rust make them preceding siblings, possibly with comments in between. An inline JS route
    handler gets a synthetic ``@app.get`` so it reads as a framework entry point.
    """
    p = node.parent
    if p is not None and p.type == "arguments":
        route = _route_call(
            node, lambda n: data[n.start_byte : n.end_byte].decode("utf-8", "ignore")
        )
        return ([f"@{route[0]}"] if route else []), 0
    found: list[Any] = []
    if p is not None and p.type == "decorated_definition":
        found = [c for c in p.children if c.type == "decorator"]
    else:
        if p is not None and p.type in ("public_field_definition", "field_definition"):
            node = p  # `@X handler = () => ..`: the decorator belongs to the field
        prev = node.prev_named_sibling
        while prev is not None and (prev.type in _DECORATOR_NODES or prev.type.endswith("comment")):
            if prev.type in _DECORATOR_NODES:
                found.append(prev)
            prev = prev.prev_named_sibling
        found.reverse()
        for c in node.children:
            if c.type == "modifiers":  # Java
                found += [m for m in c.children if m.type in _DECORATOR_NODES]
            elif c.type in _DECORATOR_NODES:
                found.append(c)
    if not found:
        return [], 0
    texts = [data[c.start_byte : c.end_byte].decode("utf-8", "replace") for c in found]
    return texts, found[0].start_point[0] + 1


_BINDINGS: dict[str, str] = {  # node type -> field holding the bound name
    "assignment": "left",  # python
    "augmented_assignment": "left",
    "assignment_expression": "left",  # js/ts/cpp/java
    "augmented_assignment_expression": "left",
    "variable_declarator": "name",  # js/ts/java
    "const_spec": "name",  # go
    "var_spec": "name",
    "assignment_statement": "left",
    "short_var_declaration": "left",
    "init_declarator": "declarator",  # cpp
    "preproc_def": "name",
    "preproc_function_def": "name",
    "const_item": "name",  # rust
    "static_item": "name",
}
_REFERENCE_NODES = _NAME_NODES | {"shorthand_property_identifier"}


def _bound_names(n: Any) -> list[str]:
    """Names an assignment target binds or mutates (`a, b`, `X["k"]`, `module.exports.CMD`)."""
    if n.type in _REFERENCE_NODES:
        return [_node_text(n)]
    for name in ("property", "attribute", "field", "value", "object", "operand", "declarator"):
        child = n.child_by_field_name(name)
        if child is not None:
            return _bound_names(child)
    return [x for c in n.named_children for x in _bound_names(c)]


def _is_overload(decorators: list[str], imports: dict[str, str], shadowed: set[str]) -> bool:
    """Does a decorator resolve to `typing.overload`, however it was imported?"""
    for line in decorators:
        head, dot, tail = line[1:].split("#")[0].strip().partition(".")
        if head in shadowed:
            continue
        target = imports.get(head, head) + dot + tail
        if target in ("typing.overload", "typing_extensions.overload"):
            return True
        if target == "overload" and {"*typing", "*typing_extensions"} & imports.keys():
            return True
    return False


_VENDOR_DIRS = ("vendor/", "third_party/", "static/lib/", "bower_components/")
_BANNER_RX = re.compile(r"/\*!|@license|@preserve|\bjQuery v|\(c\)[^\n]{0,80}\|\s*MIT", re.I)
_MAX_JS_BYTES = 200_000


def looks_vendored(path: Path, rel: str, size: int, head: str | None = None) -> bool:
    """True for bundled third-party code: vendor dirs, license-banner files, huge JS files."""
    posix = "/" + rel
    if any(f"/{d}" in posix for d in _VENDOR_DIRS):
        return True
    if path.suffix.lower() not in (".js", ".jsx", ".mjs", ".cjs"):
        return False
    if size > _MAX_JS_BYTES:
        return True
    if head is None:
        head = _read_head(path)
    # minified bundles: 200+ chars/line on average (hand-written code is ~40)
    lines = head.split("\n")
    if len(head) >= 2048 and len(head) > 200 * len(lines):
        return True
    # a license banner alone is not enough: first-party files carry them too
    big = size > 100_000 or any(len(ln) > 1000 for ln in lines)
    return big and bool(_BANNER_RX.search(head[:2048]))


_GIT_TIMEOUT = 60.0
# one git-config item: comment, section header, or `name [= value]` (quotes may hold # and ;)
_GIT_CONFIG_RX = re.compile(
    r"""[#;][^\n]*
    |\[\s*(?P<section>[\w.-]+)(?P<sub>\s+"(?:\\.|[^"\\\n])*")?\s*\]
    |(?P<name>[A-Za-z][\w-]*)[ \t]*
    (?:=(?P<value>(?:"(?:\\[\s\S]|[^"\\\n])*"|\\[\s\S]|[^"\\\n#;])*))?
    """,
    re.X,
)


class _RepoRules(NamedTuple):
    excluded: set[str]  # git-ignored paths, relative to the directory asked about
    submodules: set[str]
    root_ignored: bool = False
    git_failed: bool = False


def _repo_rules(root: Path, deadline: float, use_git: bool) -> _RepoRules:
    """What the repository at or above `root` says about the files under `root`.

    Only the repository's own ignore files count (.gitignore, info/exclude), never
    core.excludesFile: results must not depend on the user or read outside the project.
    Tracked files are never ignored. When git cannot answer, nothing is hidden.
    """
    if not any(os.path.lexists(d / ".git") for d in (root, *root.parents)):
        return _RepoRules(set(), set())
    if not use_git:
        return _RepoRules(set(), _submodules(root), git_failed=True)
    from axiom.cli import GitError, _git, _inert_env

    def left() -> float:
        if (seconds := deadline - time.monotonic()) <= 0:
            raise GitError("git ran out of time for file discovery")
        return seconds

    try:
        env = _inert_env(root, left(), (("core.excludesFile", os.devnull),))

        def git(*args: str) -> str:
            return _git(root, *args, raw=True, env=env, timeout=left())

        staged = git("ls-files", "-z", "--stage").split("\0")
        submodules = {e.partition("\t")[2] for e in staged if e.startswith("160000 ")}
        # a work tree is never ignored by its own rules; a directory inside one can be
        if not os.path.lexists(root / ".git"):
            try:
                git("check-ignore", "-q", "--", ".")
                return _RepoRules(set(), submodules, root_ignored=True)
            except GitError as exc:
                if exc.returncode != 1:  # 1: not ignored
                    raise
        listing = ("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        ignored = git(*listing, "--", ".").split("\0")
    except RuntimeError as exc:
        logger.warning("Ignore rules not applied to %s: %s", root, exc)
        return _RepoRules(set(), _submodules(root), git_failed=True)
    if "./" in ignored:  # everything here is ignored, yet this directory was asked for
        return _RepoRules(set(), submodules, root_ignored=True)
    return _RepoRules({e.rstrip("/") for e in ignored if e}, submodules)


def _config_value(raw: str) -> str:
    """Decode a git-config value: quotes, escapes, line continuations, outer blanks."""
    out: list[str] = []
    keep, quoted = 0, False
    for tok in re.findall(r"\\[\s\S]|[\s\S]", raw):
        if tok == '"':
            quoted, keep = not quoted, len(out)
        elif tok == "\\\n" or (tok in (" ", "\t") and not quoted and not out):
            continue
        else:
            out.append({"n": "\n", "t": "\t", "b": "\b"}.get(tok[1], tok[1]) if tok[1:] else tok)
            if quoted or tok not in (" ", "\t"):
                keep = len(out)
    return "".join(out[:keep])


def _gitmodules_paths(text: str) -> list[str]:
    """`submodule.<name>.path` values of a .gitmodules file, for when git cannot be run."""
    paths: list[str] = []
    wanted = False
    for m in _GIT_CONFIG_RX.finditer(text.replace("\r\n", "\n")):
        if section := m["section"]:
            section = section.lower()
            wanted = section.startswith("submodule.") or bool(section == "submodule" and m["sub"])
        elif wanted and (m["name"] or "").lower() == "path" and m["value"] is not None:
            paths.append(_config_value(m["value"]))
    return paths


def _submodules(root: Path) -> set[str]:
    """Submodule paths under `root` according to .gitmodules, for when git cannot be run."""
    top = next((d for d in (root, *root.parents) if os.path.lexists(d / ".git")), root)
    modules = top / ".gitmodules"
    try:
        found = _gitmodules_paths(os.fsdecode(read_beneath(top, modules.name, MAX_FILE_BYTES)))
    except FileNotFoundError:
        return set()
    except OSError as exc:
        logger.warning("Cannot read %s: %s", modules, exc)
        return set()
    below = root.relative_to(top).as_posix()
    prefix = "" if below == "." else below + "/"
    paths = (posixpath.normpath(p) for p in found)
    return {p[len(prefix) :] for p in paths if p.startswith(prefix)}


def collect_source_files(
    root: str,
    languages: list[str] | None = None,
    keep: Collection[Path] = (),
    skipped: list[str] | None = None,
    canonical_root: bool = False,
) -> list[str]:
    """Walk a project root for supported source files, skipping deps/build/generated files.

    Also skipped: what git ignores, and repositories nested in a work tree (stray clones,
    worktrees). Submodules, and clones under a directory that is not itself in a work tree, are
    walked under their own ignore rules. Both kinds of omission are logged.

    ``keep`` holds resolved paths that are never skipped as generated/vendored (the files a
    `--base` diff changed); ``skipped`` collects the root-relative paths that were.
    ``canonical_root`` is for a stored project root: if it has since become a symlink, nothing
    is read (the CLI leaves it off, so a user may point at a linked checkout).

    The root is opened once and the tree listed and read through that handle, so replacing
    the root mid-walk cannot bring in another directory's names or contents.

    Ignored directory names are pruned during the walk (never descended into) and only
    apply below ``root``, so a project living under e.g. ``~/build/app`` still works.
    """
    if not os.path.isdir(root):
        return []
    wanted = {lang.lower() for lang in languages} if languages else None
    if wanted and wanted & {"c", "cpp"}:
        wanted |= {"c", "cpp"}  # one family: `.h` is tagged cpp, older projects saved `.c` as cpp
    files: list[str] = []
    root_real = Path(os.path.abspath(root)) if canonical_root else Path(root).resolve()
    try:
        project = ProjectDir(root_real)
    except OSError as exc:
        logger.warning("Cannot open %s: %s", root, exc)
        return []
    nested = ignored = 0
    with project:
        deadline = time.monotonic() + _GIT_TIMEOUT  # one budget, however many repositories
        rules = _repo_rules(root_real, deadline, True)
        excluded, submodules = rules.excluded, rules.submodules
        in_work_tree = not rules.root_ignored and any(
            os.path.lexists(d / ".git") for d in (root_real, *root_real.parents)
        )
        # prefix of each nested repository walked into -> whether git failed there or above
        repos = {"": rules.git_failed}
        for reldir, dirnames, filenames, dir_fd in project.walk():
            below = f"{reldir}/" if reldir else ""
            dirpath = os.path.join(root, reldir) if reldir else root
            base = "" if dir_fd is not None else dirpath  # names are relative to dir_fd

            kept: list[str] = []
            for d in dirnames:
                rel = below + d
                if d in IGNORE_DIRS:
                    continue
                if rel in excluded:
                    ignored += 1
                    continue
                try:
                    os.lstat(os.path.join(base, d, ".git"), dir_fd=dir_fd)
                    repository = True  # another repository
                except OSError:
                    repository = False
                if repository:
                    above = [failed for prefix, failed in repos.items() if rel.startswith(prefix)]
                    enclosed = in_work_tree or len(above) > 1
                    link = stat.S_ISLNK(os.lstat(os.path.join(base, d), dir_fd=dir_fd).st_mode)
                    if link or (enclosed and rel not in submodules):
                        nested += 1
                        continue
                    inner = _repo_rules(root_real / rel, deadline, not any(above))
                    repos[f"{rel}/"] = any(above) or inner.git_failed
                    excluded |= {f"{rel}/{p}" for p in inner.excluded}
                    submodules |= {f"{rel}/{p}" for p in inner.submodules}
                kept.append(d)
            dirnames[:] = kept

            for fname in filenames:
                i = fname.rfind(".")  # same rule as Path.suffix
                lang = EXT_TO_LANG.get(fname[i:].lower()) if 0 < i < len(fname) - 1 else None
                if not lang or (wanted is not None and lang not in wanted):
                    continue
                rel = below + fname
                if rel in excluded:
                    continue
                full = os.path.join(dirpath, fname)
                try:
                    st = os.lstat(os.path.join(base, fname), dir_fd=dir_fd)
                    if stat.S_ISLNK(st.st_mode):  # only links can leave the project
                        fd = project.open(rel)  # OSError: outside the root, broken or special
                        try:
                            size = os.fstat(fd).st_size
                        finally:
                            os.close(fd)
                    else:
                        size = st.st_size
                except OSError:
                    continue
                if size > MAX_FILE_BYTES:
                    continue
                path = Path(full)
                head = _read_head(rel, project)
                if (looks_generated(path, head) or looks_vendored(path, rel, size, head)) and not (
                    keep and path.resolve() in keep
                ):
                    if skipped is not None:
                        skipped.append(rel)
                    continue
                files.append(full)
    if nested or ignored:
        logger.warning(
            "%s: not analysed: %d nested repositories and %d git-ignored directories",
            root,
            nested,
            ignored,
        )
    files.sort()
    return files
