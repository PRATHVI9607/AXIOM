# ruff: noqa: E501
"""Patch generator & verifier (PRD §7.6): AST-driven minimal patches for Python, detection-only elsewhere.

Python findings are located with the ``ast`` module and rewritten by splicing exact source spans, so
only the matched call/expression changes (plus required imports and, for path traversal, one helper).
A candidate is ``verified`` only when the patched file compiles, the finding is gone, and nothing
outside the edited spans changed. Anything that cannot be patched safely is reported honestly as an
unverified finding with no code.
"""

from __future__ import annotations

import ast
import difflib
import importlib
import json
import logging
import re
import shlex
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from string import Formatter
from typing import NamedTuple, Protocol, TypeGuard

from axiom.core.config import get_settings
from axiom.services import llm_patch, property_check
from axiom.services.credentials import SECRET_MATCHER, looks_like_secret

logger = logging.getLogger(__name__)

# Patterns whose fix must not change results on benign input (property checks compare these only).
_BEHAVIOUR_PRESERVING = frozenset(
    {"sql_injection", "command_injection", "path_traversal", "race_condition", "unchecked_null"}
)


class Edit(NamedTuple):
    """Replace ``code[start:end]`` with ``text`` (``start == end`` is an insertion)."""

    start: int
    end: int
    text: str


@dataclass
class PatchCandidate:
    """One finding, with a verified patch when one could be produced safely."""

    pattern: str
    original: str  # affected snippet (+-2 lines of context)
    patched: str  # same region after the patch ("" when not auto-patchable)
    confidence: float
    verified: bool = False
    test_results: dict[str, int | str] | None = None
    line: int = 0
    end_line: int = 0  # last line of the flagged statement (0 = same as `line`)
    diff: str = ""  # unified diff of the whole file ("" when not auto-patchable)
    description: str = ""
    file_path: str | None = None
    patched_file: str = ""
    edits: list[Edit] = field(default_factory=list, repr=False)
    imports: tuple[str, ...] = ()
    needs_helper: bool = False
    source: str = "template"  # "llm" when a local model wrote the patch (still gated)


@dataclass
class PatternRule:
    """Pattern metadata plus a regex used only when the source cannot be parsed."""

    name: str
    detector: re.Pattern[str]
    confidence: float
    description: str


_NOT_LOADER = r"(?!.*Loader)"
# Gate severity per pattern (same bands as the GNN lexical signals); others default to 0.5.
PATTERN_SEVERITY: dict[str, float] = {
    "sql_injection": 0.85,
    "command_injection": 0.85,
    "unsafe_eval": 0.85,
    "deserialization": 0.80,
    "path_traversal": 0.75,
    "hardcoded_credentials": 0.75,
    "weak_hash": 0.30,
    "race_condition": 0.40,
    "unchecked_none": 0.30,
    "unchecked_null": 0.30,
}

PATTERNS: list[PatternRule] = [
    PatternRule(
        "sql_injection",
        re.compile(
            r"f['\"][^'\"]*\b(SELECT|INSERT|UPDATE|DELETE)\b[^'\"]*\b(FROM|INTO|SET|WHERE)\b"
            r"|['\"][^'\"]*\b(SELECT|INSERT|UPDATE|DELETE)\b[^'\"]*['\"]\s*[+%]\s*\w"
        ),
        0.5,
        "SQL built by string interpolation",
    ),
    PatternRule(
        "command_injection",
        re.compile(r"shell\s*=\s*True|\bos\.system\("),
        0.5,
        "shell command built from a string",
    ),
    PatternRule(
        "deserialization",
        re.compile(r"pickle\.loads?\(|yaml\.load\(" + _NOT_LOADER),
        0.5,
        "unsafe deserialization",
    ),
    PatternRule(
        "path_traversal",
        re.compile(r"open\([^)]{0,300}(\.\.|request\.|input\(|argv)"),
        0.4,
        "file path from user-controlled input",
    ),
    PatternRule(
        "hardcoded_credentials",
        re.compile(
            r"\b\w*(password|passwd|secret|api_key|apikey|token)\w*\s*=\s*"
            r"['\"](?!https?://)[^'\"\s]{6,}['\"]",
            re.IGNORECASE,
        ),
        0.5,
        "credential literal in source",
    ),
    PatternRule(
        "unchecked_null",
        re.compile(r"\.get\([^)]{0,300}\)\.\w+"),
        0.3,
        "Optional value dereferenced without a None check",
    ),
    PatternRule(
        "race_condition",
        re.compile(r"self\.\w+\s*\+="),
        0.3,
        "unsynchronised read-modify-write of shared state",
    ),
    PatternRule(
        "unsafe_eval",
        re.compile(r"\b(eval|exec)\s*\("),
        0.4,
        "dynamic code execution",
    ),
    PatternRule(
        "weak_hash",
        re.compile(r"hashlib\.(md5|sha1)\("),
        0.4,
        "weak hash algorithm",
    ),
]
_RULES = {r.name: r for r in PATTERNS}

_HELPER = '''def _axiom_safe_path(base, *parts):
    """Join parts under base, refusing results that escape it (added by AXIOM)."""
    root = os.path.realpath(base)
    path = os.path.realpath(os.path.join(root, *parts))
    if os.path.commonpath([root, path]) != root:
        raise ValueError(f"path escapes base directory: {path!r}")
    return path
'''
_HELPER_NAME = "_axiom_safe_path"


class _Trig(NamedTuple):
    """Substrings that must appear in the source for a detector to possibly find anything."""

    cs: tuple[str, ...]  # case-sensitive
    ci: tuple[str, ...] = ()  # matched against the lower-cased source


class _Unsupported(Exception):
    """Raised internally when a finding is real but cannot be rewritten safely."""


@dataclass
class _Finding:
    pattern: str
    line: int
    end_line: int
    confidence: float
    description: str
    edits: list[Edit] = field(default_factory=list)
    imports: tuple[str, ...] = ()
    helper: bool = False
    caveat: str = ""  # when set the patch is emitted but never marked verified


# ── Source context ────────────────────────────────────────


_INDEXED = (
    ast.Import,
    ast.ImportFrom,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.ExceptHandler,
    ast.arg,
)
_MARKER_FIELDS = frozenset({"ctx", "op", "ops"})
_FIELDS: dict[type, tuple[str, ...]] = {}


class _Ctx:
    """Parsed module plus offset helpers and import/name facts shared by detectors."""

    def __init__(self, code: str, tree: ast.Module) -> None:
        self.code = code
        self.tree = tree
        self.lines = code.split("\n")
        self.starts = [0] + [m.end() for m in re.finditer("\n", code)]
        self.nodes: list[ast.AST] = []
        self.calls: list[ast.Call] = []
        self.parents: dict[ast.AST, ast.AST] = {}
        self.alias: dict[str, str] = {}
        self.top_modules: dict[str, str] = {}
        self.other_bound: set[str] = set()
        self.imported: set[str] = set()
        self.has_helper = any(
            isinstance(n, ast.FunctionDef) and n.name == _HELPER_NAME for n in tree.body
        )
        # One breadth-first pass (same order as ast.walk) fills nodes, parents, calls and the name tables.
        todo: deque[ast.AST] = deque([tree])
        while todo:
            n = todo.popleft()
            self.nodes.append(n)
            t = type(n)
            if isinstance(n, ast.Call):
                self.calls.append(n)
            elif isinstance(n, ast.Name):
                if type(n.ctx) is ast.Store:
                    self.other_bound.add(n.id)
            elif t in _INDEXED:
                self._index(n)
            fields = _FIELDS.get(t)
            if fields is None:
                # Skip stateless marker children (Load/Store, operators): detectors read them off their parent.
                fields = _FIELDS[t] = (
                    ()
                    if t is ast.Constant
                    else tuple(f for f in n._fields if f not in _MARKER_FIELDS)
                )
            for name in fields:
                v = getattr(n, name, None)
                if isinstance(v, ast.AST):
                    self.parents[v] = n
                    todo.append(v)
                elif isinstance(v, list):
                    for c in v:
                        if isinstance(c, ast.AST):
                            self.parents[c] = n
                            todo.append(c)
        for n in tree.body:
            if isinstance(n, ast.Import):
                for a in n.names:
                    if a.asname:
                        self.top_modules[a.asname] = a.name
                    else:
                        top = a.name.split(".")[0]
                        self.top_modules[top] = top

    def _index(self, n: ast.AST) -> None:
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.asname:
                    self.alias[a.asname] = a.name
                    if a.asname != a.name:
                        self.other_bound.add(a.asname)
                else:
                    top = a.name.split(".")[0]
                    self.alias[top] = top
        elif isinstance(n, ast.ImportFrom):
            for a in n.names:
                bound = a.asname or a.name
                self.imported.add(bound)
                self.other_bound.add(bound)
                if n.module and not n.level:
                    self.alias[bound] = f"{n.module}.{a.name}"
        elif isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            self.other_bound.add(n.id)
        elif isinstance(n, ast.arg):
            self.other_bound.add(n.arg)
        elif (
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler))
            and n.name
        ):
            self.other_bound.add(n.name)

    def off(self, line: int, col: int) -> int:
        """Character offset of an AST (line, utf-8 byte column) position."""
        text = self.lines[line - 1]
        base = self.starts[line - 1]
        if text.isascii():
            return base + col
        return base + len(text.encode("utf-8")[:col].decode("utf-8", "ignore"))

    def span(self, node: ast.expr | ast.stmt) -> tuple[int, int]:
        """Character span of a node."""
        assert node.end_lineno is not None and node.end_col_offset is not None
        return self.off(node.lineno, node.col_offset), self.off(
            node.end_lineno, node.end_col_offset
        )

    def seg(self, node: ast.expr | ast.stmt) -> str:
        """Exact source text of a node."""
        s, e = self.span(node)
        return self.code[s:e]

    def resolve(self, node: ast.AST) -> str | None:
        """Dotted name of a Name/Attribute chain with import aliases resolved."""
        if isinstance(node, ast.Name):
            return self.alias.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = self.resolve(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    def imports_for(self, *mods: str) -> tuple[str, ...]:
        """Modules that must be imported for a patch; raises if a name would be shadowed."""
        out: list[str] = []
        for m in mods:
            if self.top_modules.get(m) == m:
                continue
            if m in self.other_bound:
                raise _Unsupported(f"cannot add `import {m}`: the name is already used")
            out.append(m)
        return tuple(out)

    def call_arg_is_plain(self, call: ast.Call, arg: ast.expr) -> bool:
        """True when ``arg`` is not wrapped in extra parentheses and the call has a simple shape."""
        fe = self.span(call.func)[1]
        a_s, a_e = self.span(arg)
        c_e = self.span(call)[1]
        return (
            self.code[fe:a_s].strip() == "("
            and self.code[a_e:c_e].strip() in (")", ",)")
            and not any(isinstance(a, ast.Starred) for a in call.args)
        )

    def enclosing_function(self, node: ast.AST) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        """Nearest enclosing function definition."""
        cur = self.parents.get(node)
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return cur
            cur = self.parents.get(cur)
        return None

    def line_of(self, node: ast.AST) -> tuple[int, int]:
        """(line, end_line) of a node."""
        line = getattr(node, "lineno", 1)
        return line, getattr(node, "end_lineno", None) or line


def _call_edits_finding(
    ctx: _Ctx,
    node: ast.AST,
    pattern: str,
    confidence: float,
    description: str,
    build: Callable[[], tuple[list[Edit], tuple[str, ...], bool]] | None,
) -> _Finding:
    """Make a finding; ``build`` returns (edits, imports, helper) or raises _Unsupported."""
    line, end_line = ctx.line_of(node)
    f = _Finding(pattern, line, end_line, confidence, description)
    if build is not None:
        try:
            f.edits, f.imports, f.helper = build()
        except _Unsupported as exc:
            f.confidence = min(f.confidence, 0.6)
            f.description = f"{description} Not auto-patched: {exc}."
            f.edits = []
    return f


# ── SQL injection ─────────────────────────────────────────

_EXEC_ATTRS = {"execute", "executemany", "executescript", "mogrify", "raw"}
_TRIG_SQL = _Trig(("execute", "mogrify", "raw", "SELECT", "INSERT", "UPDATE", "DELETE"))
_SQL_RE = re.compile(
    r"\bSELECT\b.+\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\b.+\bSET\b|\bDELETE\s+FROM\b",
    re.DOTALL,
)
_IDENT_CTX = re.compile(r"\b(FROM|INTO|UPDATE|JOIN|TABLE|BY)\s*$", re.IGNORECASE)
_PCT = re.compile(r"%(.)", re.DOTALL)
Token = tuple[str, str]  # ("lit", text) | ("val", python source)


def _sql_parts(ctx: _Ctx, node: ast.expr) -> tuple[list[Token], str | None] | None:
    """Split a dynamic-string expression into literal/value tokens; None if not that shape."""
    if isinstance(node, ast.JoinedStr):
        parts: list[Token] = []
        problem = None
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(("lit", str(v.value)))
            elif isinstance(v, ast.FormattedValue):
                if v.conversion != -1 or v.format_spec is not None:
                    problem = "f-string uses a conversion or format spec"
                parts.append(("val", ast.unparse(v.value)))
        return parts, problem
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        toks: list[Token] = []
        problem = None

        def walk(n: ast.expr) -> None:
            nonlocal problem
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
                walk(n.left)
                walk(n.right)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                toks.append(("lit", n.value))
            elif isinstance(n, ast.JoinedStr):
                sub = _sql_parts(ctx, n)
                assert sub is not None
                toks.extend(sub[0])
                problem = problem or sub[1]
            else:
                toks.append(("val", ctx.seg(n)))

        walk(node)
        if any(k == "lit" for k, _ in toks) and any(k == "val" for k, _ in toks):
            return toks, problem
        return None
    if (
        isinstance(node, ast.BinOp)
        and isinstance(node.op, ast.Mod)
        and isinstance(node.left, ast.Constant)
        and isinstance(node.left.value, str)
    ):
        return _percent_parts(ctx, node.left.value, node.right)
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
        and isinstance(node.func.value, ast.Constant)
        and isinstance(node.func.value.value, str)
    ):
        return _format_parts(ctx, node.func.value.value, node)
    return None


def _percent_parts(ctx: _Ctx, text: str, right: ast.expr) -> tuple[list[Token], str | None]:
    args: list[ast.expr] = list(right.elts) if isinstance(right, ast.Tuple) else [right]
    toks: list[Token] = []
    pos = 0
    used = 0
    problem = None
    if isinstance(right, ast.Dict) or any(isinstance(a, ast.Starred) for a in args):
        problem = "dict or starred operands"
    for m in _PCT.finditer(text):
        toks.append(("lit", text[pos : m.start()]))
        pos = m.end()
        spec = m.group(1)
        if spec == "%":
            toks.append(("lit", "%"))
        elif spec in "sd" and problem is None and used < len(args):
            toks.append(("val", ctx.seg(args[used])))
            used += 1
        else:
            problem = problem or "unsupported % format spec"
            toks.append(("val", "?"))
    toks.append(("lit", text[pos:]))
    if problem is None and used != len(args):
        problem = "argument count mismatch"
    return toks, problem


def _format_parts(ctx: _Ctx, fmt: str, node: ast.Call) -> tuple[list[Token], str | None]:
    toks: list[Token] = []
    problem = None
    auto = 0
    if (
        node.keywords
        and any(k.arg is None for k in node.keywords)
        or any(isinstance(a, ast.Starred) for a in node.args)
    ):
        problem = "starred arguments"
    kwargs = {k.arg: k.value for k in node.keywords if k.arg}
    try:
        parsed = list(Formatter().parse(fmt))
    except ValueError:
        return [("lit", fmt), ("val", "?")], "malformed format string"
    for lit, field_name, spec, conv in parsed:
        if lit:
            toks.append(("lit", lit))
        if field_name is None:
            continue
        if spec or conv or not re.fullmatch(r"\d*|\w+", field_name):
            problem = problem or "format field with spec, conversion or attribute access"
            toks.append(("val", "?"))
            continue
        value: ast.expr | None
        if field_name == "":
            value = node.args[auto] if auto < len(node.args) else None
            auto += 1
        elif field_name.isdigit():
            idx = int(field_name)
            value = node.args[idx] if idx < len(node.args) else None
        else:
            value = kwargs.get(field_name)
        if value is None:
            problem = problem or "unresolved format field"
            toks.append(("val", "?"))
        else:
            toks.append(("val", ctx.seg(value)))
    return toks, problem


def _compose_sql(tokens: list[Token], ph: str) -> tuple[str, list[str]]:
    """Turn tokens into a parameterised query; raises _Unsupported when placeholders cannot fit."""
    toks = [list(t) for t in tokens]
    for i, t in enumerate(toks):
        if t[0] != "val":
            continue
        prev = toks[i - 1] if i > 0 and toks[i - 1][0] == "lit" else None
        nxt = toks[i + 1] if i + 1 < len(toks) and toks[i + 1][0] == "lit" else None
        pq = prev[1][-1:] if prev else ""
        nq = nxt[1][:1] if nxt else ""
        if pq in "'\"" and pq and pq == nq and prev and nxt:
            prev[1] = prev[1][:-1]
            nxt[1] = nxt[1][1:]
    out: list[str] = []
    params: list[str] = []
    quote = ""
    for kind, text in toks:
        if kind == "lit":
            for ch in text:
                if quote:
                    quote = "" if ch == quote else quote
                elif ch in "'\"":
                    quote = ch
            out.append(text.replace("%", "%%") if ph == "%s" else text)
        else:
            if quote:
                raise _Unsupported("value sits inside a quoted SQL fragment (e.g. LIKE '%...%')")
            if _IDENT_CTX.search("".join(out)):
                raise _Unsupported("value is a table/column identifier; use an allow-list instead")
            out.append(ph)
            params.append(text)
    if not params:
        raise _Unsupported("no interpolated values left")
    return "".join(out), params


_DRIVER_PH = {
    "sqlite3.connect": "?",
    "psycopg2.connect": "%s",
    "psycopg.connect": "%s",
    "pymysql.connect": "%s",
    "MySQLdb.connect": "%s",
}
_SA_RECV = re.compile(r"session|engine|\bsess\b|\bsa_", re.IGNORECASE)


def _scope_assigns(nodes: list[ast.AST], name: str) -> list[ast.expr]:
    """Values bound to ``name`` by assignment or ``with ... as`` among ``nodes``."""
    out: list[ast.expr] = []
    for n in nodes:
        if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in n.targets
        ):
            out.append(n.value)
        elif (
            isinstance(n, ast.withitem)
            and isinstance(n.optional_vars, ast.Name)
            and n.optional_vars.id == name
        ):
            out.append(n.context_expr)
    return out


def _module_nodes(ctx: _Ctx) -> list[ast.AST]:
    """Module-level nodes, excluding function and class bodies."""
    out: list[ast.AST] = []
    stack: list[ast.AST] = list(ctx.tree.body)
    while stack:
        n = stack.pop()
        out.append(n)
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))
    return out


def _drivers(
    ctx: _Ctx,
    node: ast.AST,
    scope: ast.FunctionDef | ast.AsyncFunctionDef | None,
    depth: int = 0,
) -> set[str] | None:
    """Placeholder styles of every `*.connect(...)` the receiver may come from; None if untraceable."""
    if depth > 6:
        return None
    if isinstance(node, ast.Call):
        name = ctx.resolve(node.func)
        if name in _DRIVER_PH:
            return {_DRIVER_PH[name]}
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("cursor", "execute"):
            return _drivers(ctx, node.func.value, scope, depth + 1)
        return None
    if not isinstance(node, ast.Name):
        return None
    values: list[ast.expr] = []
    if scope is not None:
        a = scope.args
        if node.id in {x.arg for x in a.args + a.kwonlyargs + a.posonlyargs}:
            return None
        if any(isinstance(g, ast.Global) and node.id in g.names for g in ast.walk(scope)):
            return None
        values = _scope_assigns(list(ast.walk(scope)), node.id)
    if not values:
        if node.id in ctx.imported:
            return None
        values = _scope_assigns(_module_nodes(ctx), node.id)
    found: set[str] = set()
    for v in values:
        sub = _drivers(ctx, v, scope, depth + 1)
        if sub is None:
            return None
        found |= sub
    return found or None


def _is_sqlalchemy(ctx: _Ctx, recv: ast.expr) -> bool:
    return bool(_SA_RECV.search(ctx.seg(recv))) or any(
        v.startswith("sqlalchemy") for v in ctx.alias.values()
    )


def _detect_sql(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    covered: set[int] = set()
    psycopg_style = any(
        v.startswith(("psycopg", "pymysql", "mysql", "MySQLdb")) for v in ctx.alias.values()
    )
    asyncpg = any(v.startswith("asyncpg") for v in ctx.alias.values())
    guess = "%s" if psycopg_style else "?"

    def classify(node: ast.expr, ci: bool) -> tuple[list[Token], str | None] | None:
        got = _sql_parts(ctx, node)
        if got is None:
            return None
        lits = "".join(t for k, t in got[0] if k == "lit")
        if not any(k == "val" for k, _ in got[0]):
            return None
        pat = _SQL_RE if not ci else re.compile(_SQL_RE.pattern, re.DOTALL | re.IGNORECASE)
        return got if pat.search(lits) else None

    for call in ctx.calls:
        if not (
            isinstance(call.func, ast.Attribute) and call.func.attr in _EXEC_ATTRS and call.args
        ):
            continue
        arg = call.args[0]
        recv = call.func.value
        query_node, wrapped = arg, False
        if (
            isinstance(arg, ast.Call)
            and ctx.resolve(arg.func) in ("text", "sqlalchemy.text")
            and len(arg.args) == 1
        ):
            query_node, wrapped = arg.args[0], True
        got = classify(query_node, ci=True)
        if got is None:
            continue
        covered.update(id(n) for n in ast.walk(arg))
        tokens, problem = got
        drivers = _drivers(ctx, recv, ctx.enclosing_function(call))
        certain = drivers is not None and len(drivers) == 1
        sa = wrapped or (not certain and _is_sqlalchemy(ctx, recv))
        ph = next(iter(drivers)) if certain and drivers else guess

        def build(
            call: ast.Call = call,
            arg: ast.expr = arg,
            tokens: list[Token] = tokens,
            problem: str | None = problem,
            sa: bool = sa,
            ph: str = ph,
            method: str = call.func.attr,
        ) -> tuple[list[Edit], tuple[str, ...], bool]:
            if sa:
                raise _Unsupported(
                    "SQLAlchemy needs text() with named :params, e.g."
                    " session.execute(text('... WHERE id = :id'), {'id': value})"
                )
            if problem:
                raise _Unsupported(problem)
            if method == "executescript":
                raise _Unsupported(
                    "executescript takes no parameters; split it into execute() calls"
                )
            if asyncpg:
                raise _Unsupported("asyncpg uses $n placeholders")
            if len(call.args) != 1 or call.keywords or not ctx.call_arg_is_plain(call, arg):
                raise _Unsupported("call already has parameters or an unusual shape")
            query, params = _compose_sql(tokens, ph)
            tup = "(" + ", ".join(params) + ("," if len(params) == 1 else "") + ")"
            s, e = ctx.span(arg)
            return [Edit(s, e, f"{json.dumps(query, ensure_ascii=False)}, {tup}")], (), False

        desc = (
            f"Query is built by string interpolation. Pass values as bound parameters ({ph} placeholders)"
            " so the driver escapes them."
        )
        f = _call_edits_finding(ctx, call, "sql_injection", 0.9 if certain else 0.6, desc, build)
        if f.edits and not certain:
            f.caveat = (
                f"Assumes {ph!r} placeholders, but the DB driver could not be traced to"
                " sqlite3/psycopg/pymysql.connect() in this file; confirm the paramstyle."
            )
        out.append(f)

    for n in ctx.nodes:
        if id(n) in covered or not isinstance(n, (ast.JoinedStr, ast.BinOp, ast.Call)):
            continue
        got = classify(n, ci=False) if isinstance(n, ast.expr) else None
        if got is None:
            continue
        covered.update(id(c) for c in ast.walk(n))
        out.append(
            _call_edits_finding(
                ctx,
                n,
                "sql_injection",
                0.55,
                "SQL text is assembled with string interpolation; pass values as bound parameters when executing it.",
                None,
            )
        )
    return out


# ── Command injection ─────────────────────────────────────

_SUBPROC = {
    "subprocess.run",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "subprocess.Popen",
}
_SHELL_DESC = (
    "Shell command assembled from a string. The patch splits it into an argv list and disables"
    " the shell; commands relying on pipes, globbing or shell variables need rewriting by hand."
)


def _is_const(n: ast.expr) -> TypeGuard[ast.Constant]:
    return isinstance(n, ast.Constant)


_SHELL_META = re.compile(r"[|;&<>$`*?\[\]{}~\n\\]|^\s*\w+=")


def _shell_meta(node: ast.expr) -> bool:
    """True when literal parts of a command string use shell syntax shlex.split would break."""
    return any(
        isinstance(n, ast.Constant) and isinstance(n.value, str) and _SHELL_META.search(n.value)
        for n in ast.walk(node)
    )


_META_CAVEAT = (
    "Command text uses shell syntax (pipes, redirects, ; & $); shlex.split would pass them as"
    " literal arguments. Rewrite by hand as an argv list."
)


_UNKNOWN_CAVEAT = (
    "Command content is not visible here: verify the command has no shell syntax"
    " (pipes/redirects/globs) before applying."
)


def _shell_caveat(cmd: ast.expr) -> str:
    """Caveat for a shell command; empty only for f-strings whose literal parts are plain."""
    if not isinstance(cmd, ast.JoinedStr):
        return _UNKNOWN_CAVEAT
    return _META_CAVEAT if _shell_meta(cmd) else ""


_FIELD = re.compile("\ue000(\\d+)\ue001")


def _argv_text(ctx: _Ctx, cmd: ast.expr) -> tuple[str, bool]:
    """Python source of the argv for shell command ``cmd``, and whether it needs `import shlex`.

    An f-string is split on its literal template only, each `{field}` stays ONE argv element
    (shlex.split after interpolation would split on spaces inside the value). Anything else
    falls back to `shlex.split(expr)`.
    """
    if not isinstance(cmd, ast.JoinedStr):
        return f"shlex.split({ctx.seg(cmd)})", True
    tpl = ""
    fields: list[str] = []
    for v in cmd.values:
        if isinstance(v, ast.Constant):
            tpl += str(v.value)
        elif isinstance(v, ast.FormattedValue) and v.conversion == -1 and v.format_spec is None:
            tpl += f"\ue000{len(fields)}\ue001"
            fields.append(ctx.seg(v.value))
        else:
            raise _Unsupported("f-string field with a conversion or format spec")
    try:
        words = shlex.split(tpl)
    except ValueError as exc:
        raise _Unsupported(f"command template is not shell-splittable ({exc})") from exc
    if not words:
        raise _Unsupported("empty command template")
    if _FIELD.search(words[0]):  # f"{cmd}" / f"{EDITOR} {path}": the value chooses the program
        raise _Unsupported("the program name comes from a value; build the argv list by hand")
    items = []
    for w in words:
        pieces = _FIELD.split(w)  # literal, index, literal, index, ...
        items.append(
            " + ".join(
                f"str({fields[int(x)]})" if i % 2 else repr(x)
                for i, x in enumerate(pieces)
                if i % 2 or x
            )
        )
    return f"[{', '.join(items)}]", False


_TRIG_COMMAND = _Trig(("subprocess", "system", "popen", "shell"))


def _detect_command(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    for call in ctx.calls:
        name = ctx.resolve(call.func)
        if name in _SUBPROC:
            shell_kw = next((k for k in call.keywords if k.arg == "shell"), None)
            if shell_kw is None or not (_is_const(shell_kw.value) and shell_kw.value.value is True):
                continue
            cmd = (
                call.args[0]
                if call.args
                else next((k.value for k in call.keywords if k.arg == "args"), None)
            )
            if cmd is not None and _is_const(cmd):
                continue
            if cmd is not None and "shlex.quote" in ctx.seg(cmd):
                continue

            def build(
                call: ast.Call = call, cmd: ast.expr | None = cmd, shell_kw: ast.keyword = shell_kw
            ) -> tuple[list[Edit], tuple[str, ...], bool]:
                if cmd is None or not call.args or any(k.arg is None for k in call.keywords):
                    raise _Unsupported("command is not a plain first positional argument")
                if isinstance(cmd, (ast.List, ast.Tuple, ast.Starred)):
                    raise _Unsupported(
                        "argument list combined with shell=True has shell-specific semantics"
                    )
                if any(k.arg == "executable" for k in call.keywords):
                    raise _Unsupported("executable= would run the program with the command text")
                argv, needs_shlex = _argv_text(ctx, cmd)
                imports = ctx.imports_for("shlex") if needs_shlex else ()
                cs, ce = ctx.span(cmd)
                ks, ke = ctx.span(shell_kw.value)
                return ([Edit(cs, ce, argv), Edit(ks, ke, "False")], imports, False)

            risky = cmd is not None and isinstance(cmd, (ast.JoinedStr, ast.BinOp))
            f = _call_edits_finding(
                ctx, call, "command_injection", 0.7 if risky else 0.88, _SHELL_DESC, build
            )
            if f.edits and cmd is not None and (cav := _shell_caveat(cmd)):
                f.caveat, f.confidence = cav, min(f.confidence, 0.6)
            out.append(f)
        elif name == "os.system" and call.args and not _is_const(call.args[0]):
            arg = call.args[0]

            def build_sys(
                call: ast.Call = call, arg: ast.expr = arg
            ) -> tuple[list[Edit], tuple[str, ...], bool]:
                if len(call.args) != 1 or call.keywords or isinstance(arg, ast.Starred):
                    raise _Unsupported("unusual os.system call shape")
                argv, needs_shlex = _argv_text(ctx, arg)
                imports = ctx.imports_for(*(("shlex",) if needs_shlex else ()), "subprocess")
                s, e = ctx.span(call)
                tail = "" if isinstance(ctx.parents.get(call), ast.Expr) else ".returncode"
                text = f"subprocess.run({argv}, check=False){tail}"
                return [Edit(s, e, text)], imports, False

            risky = isinstance(arg, (ast.JoinedStr, ast.BinOp))
            f = _call_edits_finding(
                ctx, call, "command_injection", 0.7 if risky else 0.85, _SHELL_DESC, build_sys
            )
            if f.edits and (cav := _shell_caveat(arg)):
                f.caveat, f.confidence = cav, min(f.confidence, 0.6)
            out.append(f)
        elif (
            name in ("os.popen", "subprocess.getoutput", "subprocess.getstatusoutput")
            and call.args
            and not _is_const(call.args[0])
        ):
            out.append(
                _call_edits_finding(
                    ctx,
                    call,
                    "command_injection",
                    0.7,
                    f"{name} always runs through the shell; use subprocess.run with an argv list.",
                    None,
                )
            )
    return out


# ── Unsafe deserialization / eval / weak hash ─────────────


def _attr_edit(ctx: _Ctx, func: ast.expr, new_attr: str) -> list[Edit]:
    """Edit replacing only the trailing attribute name of ``module.attr``."""
    if not isinstance(func, ast.Attribute):
        raise _Unsupported("imported by bare name; rename it manually")
    s, e = ctx.span(func)
    if not ctx.code[s:e].endswith(func.attr):
        raise _Unsupported("unusual formatting")
    return [Edit(e - len(func.attr), e, new_attr)]


_UNSAFE_LOADERS = ("SafeLoader", "CSafeLoader", "BaseLoader")
_PICKLE_LIKE = {
    "pickle.loads",
    "pickle.load",
    "cPickle.loads",
    "cPickle.load",
    "dill.loads",
    "dill.load",
    "marshal.loads",
}


_TRIG_DESER = _Trig(("yaml", "pickle", "Pickle", "dill", "marshal"))


def _detect_deser(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    for call in ctx.calls:
        name = ctx.resolve(call.func)
        if name in ("yaml.load", "yaml.load_all"):
            loader = next((k.value for k in call.keywords if k.arg == "Loader"), None)
            if loader is None and len(call.args) > 1:
                loader = call.args[1]
            if loader is not None and (ctx.resolve(loader) or "").endswith(_UNSAFE_LOADERS):
                continue

            def build(
                call: ast.Call = call, name: str = name
            ) -> tuple[list[Edit], tuple[str, ...], bool]:
                if len(call.args) != 1 or call.keywords:
                    raise _Unsupported(
                        "explicit Loader argument; replace it with safe_load by hand"
                    )
                return (
                    _attr_edit(
                        ctx, call.func, "safe_load" if name == "yaml.load" else "safe_load_all"
                    ),
                    (),
                    False,
                )

            out.append(
                _call_edits_finding(
                    ctx,
                    call,
                    "deserialization",
                    0.9,
                    "yaml.load can construct arbitrary Python objects; safe_load only builds plain data.",
                    build,
                )
            )
        elif name in _PICKLE_LIKE and call.args and not _is_const(call.args[0]):
            out.append(
                _call_edits_finding(
                    ctx,
                    call,
                    "deserialization",
                    0.5,
                    f"{name} on untrusted data allows arbitrary code execution. Not auto-patched: switching to"
                    " json changes semantics. Use json (or authenticate the payload with hmac before loading).",
                    None,
                )
            )
    return out


_TRIG_EVAL = _Trig(("eval", "exec"))


def _detect_eval(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    for call in ctx.calls:
        if not (isinstance(call.func, ast.Name) and call.func.id in ("eval", "exec")):
            continue
        if call.func.id in ctx.other_bound or not call.args or _is_const(call.args[0]):
            continue
        if call.func.id == "exec":
            out.append(
                _call_edits_finding(
                    ctx,
                    call,
                    "unsafe_eval",
                    0.7,
                    "exec runs arbitrary code; remove it or sandbox it.",
                    None,
                )
            )
            continue
        arg = call.args[0]

        def build(
            call: ast.Call = call, arg: ast.expr = arg
        ) -> tuple[list[Edit], tuple[str, ...], bool]:
            if len(call.args) != 1 or call.keywords:
                raise _Unsupported("eval has explicit namespaces")
            if isinstance(arg, (ast.JoinedStr, ast.BinOp, ast.Starred)) or (
                isinstance(arg, ast.Call) and ctx.resolve(arg.func) == "compile"
            ):
                raise _Unsupported("argument looks like code, not a literal")
            imports = ctx.imports_for("ast")
            s, e = ctx.span(call.func)
            return [Edit(s, e, "ast.literal_eval")], imports, False

        out.append(
            _call_edits_finding(
                ctx,
                call,
                "unsafe_eval",
                0.6,
                "eval executes arbitrary expressions. ast.literal_eval accepts only literals; it will raise"
                " if the input is genuinely meant to be code.",
                build,
            )
        )
    return out


_TRIG_HASH = _Trig(("md5", "sha1"))


def _detect_hash(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    for call in ctx.calls:
        name = ctx.resolve(call.func)
        if name not in ("hashlib.md5", "hashlib.sha1"):
            continue
        if any(
            k.arg == "usedforsecurity" and _is_const(k.value) and k.value.value is False
            for k in call.keywords
        ):
            continue

        def build(call: ast.Call = call) -> tuple[list[Edit], tuple[str, ...], bool]:
            return _attr_edit(ctx, call.func, "sha256"), (), False

        out.append(
            _call_edits_finding(
                ctx,
                call,
                "weak_hash",
                0.7,
                f"{name.split('.')[1]} is collision-prone. Patched to sha256; digests change, so stored hashes"
                " must be regenerated. Pass usedforsecurity=False if this is only a checksum.",
                build,
            )
        )
    return out


# ── Path traversal ────────────────────────────────────────


def _taint_kind(ctx: _Ctx, arg: ast.expr, params: set[str]) -> str | None:
    """'source' for request/input/argv data, 'param' for a parameter inside a composed path."""
    names = set()
    for n in ast.walk(arg):
        if isinstance(n, ast.Name):
            names.add(n.id)
            if n.id == "request" or n.id == "argv":
                return "source"
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "input":
            return "source"
        if isinstance(n, ast.Attribute) and (ctx.resolve(n) or "").startswith(
            ("sys.argv", "flask.request")
        ):
            return "source"
    composite = isinstance(arg, (ast.JoinedStr, ast.BinOp)) or (
        isinstance(arg, ast.Call) and ctx.resolve(arg.func) == "os.path.join"
    )
    if composite and names & params:
        return "param"
    return None


_TRIG_PATH = _Trig(("open",))


def _detect_path(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    for call in ctx.calls:
        if not (isinstance(call.func, ast.Name) and call.func.id == "open" and call.args):
            continue
        arg = call.args[0]
        if (
            isinstance(arg, ast.Call)
            and isinstance(arg.func, ast.Name)
            and arg.func.id == _HELPER_NAME
        ):
            continue
        fn = ctx.enclosing_function(call)
        params = set()
        if fn is not None:
            a = fn.args
            params = {x.arg for x in a.args + a.kwonlyargs + a.posonlyargs} - {"self", "cls"}
        kind = _taint_kind(ctx, arg, params)
        if kind is None:
            continue

        def build(
            call: ast.Call = call, arg: ast.expr = arg
        ) -> tuple[list[Edit], tuple[str, ...], bool]:
            if not ctx.call_arg_is_plain(call, arg):
                raise _Unsupported("unusual call shape")
            imports = ctx.imports_for("os")
            if (
                isinstance(arg, ast.Call)
                and ctx.resolve(arg.func) == "os.path.join"
                and len(arg.args) >= 2
            ):
                s, e = ctx.span(arg.func)
                return [Edit(s, e, _HELPER_NAME)], imports, True
            if isinstance(arg, (ast.JoinedStr, ast.BinOp)):
                raise _Unsupported(
                    "composed path; build it with os.path.join(base, user) so it can be confined"
                )
            s, e = ctx.span(arg)
            return [Edit(s, e, f"{_HELPER_NAME}(os.getcwd(), {ctx.code[s:e]})")], imports, True

        out.append(
            _call_edits_finding(
                ctx,
                call,
                "path_traversal",
                0.85 if kind == "source" else 0.6,
                "open() path comes from user-controlled input. The patch confines it under a base directory"
                f" via {_HELPER_NAME}; replace os.getcwd() with the directory you intend to serve.",
                build,
            )
        )
    return out


# ── Hard-coded credentials ────────────────────────────────

_CRED_NAME = re.compile(
    r"password|passwd|secret|api_?key|token|private_?key|credential", re.IGNORECASE
)
_CRED_SKIP_SUFFIX = {
    "url", "uri", "name", "path", "file", "type", "header", "field", "prefix", "endpoint", "id",
    "ttl", "env", "var", "label", "class", "length", "len", "size", "expiry", "expires", "param", "dir",
}  # fmt: skip
_CRED_VALUE_SKIP = re.compile(r"^(<.*>|\$\{.*\}|%\(.*\)s|\{\{.*\}\}|x+|\*+|[A-Z][A-Z0-9_]*)$")


def _cred_name(name: str) -> bool:
    low = name.lower()
    return bool(_CRED_NAME.search(low)) and low.rsplit("_", 1)[-1] not in _CRED_SKIP_SUFFIX


def _cred_value(node: ast.expr, name: str) -> bool:
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    v = node.value
    return (
        not re.match(r"https?://", v)
        and not _CRED_VALUE_SKIP.match(v)
        and looks_like_secret(name, v)
    )


_TRIG_CREDS = _Trig(
    (),
    (
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "token",
        "private_key",
        "privatekey",
        "credential",
    ),
)  # mirrors _CRED_NAME (case-insensitive)


def _detect_creds(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []

    def emit(node: ast.AST, name: str, value: ast.expr, ok: bool, conf: float) -> None:
        def build() -> tuple[list[Edit], tuple[str, ...], bool]:
            if not ok:
                raise _Unsupported("chained or unpacked assignment")
            imports = ctx.imports_for("os")
            s, e = ctx.span(value)
            return [Edit(s, e, f'os.environ["{name.upper()}"]')], imports, False

        out.append(
            _call_edits_finding(
                ctx,
                node,
                "hardcoded_credentials",
                conf,
                f"Credential `{name}` is hard-coded. Patched to read it from the environment variable"
                f" {name.upper()} (a missing variable raises KeyError, never an empty secret); rotate the exposed value.",
                build,
            )
        )

    for n in ctx.nodes:
        if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            for t in targets:
                tname = (
                    t.id
                    if isinstance(t, ast.Name)
                    else (
                        t.attr
                        if isinstance(t, ast.Attribute)
                        # app.config["SECRET_KEY"] = "..."
                        else (
                            t.slice.value
                            if isinstance(t, ast.Subscript)
                            and isinstance(t.slice, ast.Constant)
                            and isinstance(t.slice.value, str)
                            else None
                        )
                    )
                )
                if tname and _cred_name(tname) and _cred_value(n.value, tname):
                    emit(n, tname, n.value, len(targets) == 1, 0.85)
                    break
        elif (
            isinstance(n, ast.keyword)
            and n.arg
            and _cred_name(n.arg)
            and _cred_value(n.value, n.arg)
        ):
            emit(n.value, n.arg, n.value, True, 0.75)
    return out


# ── Unchecked None / race condition (finding only) ────────


_TRIG_NULL = _Trig(("get", "match", "search"))


def _detect_null(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    for n in ctx.nodes:
        if not (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)):
            continue
        inner = n.value
        name = ctx.resolve(inner.func)
        if name in ("re.match", "re.search", "re.fullmatch"):
            conf = 0.55
        elif (
            isinstance(inner.func, ast.Attribute)
            and inner.func.attr == "get"
            and len(inner.args) == 1
            and not inner.keywords
        ):
            recv = inner.func.value
            root = recv
            while isinstance(root, ast.Attribute):
                root = root.value
            rname = ctx.resolve(recv) or ""
            if (
                isinstance(root, ast.Name)
                and root.id in ctx.alias
                and not rname.startswith("os.environ")
            ):
                continue
            if re.search(r"session|client|http|requests", ctx.seg(recv), re.IGNORECASE):
                continue
            conf = 0.5
        else:
            continue
        out.append(
            _call_edits_finding(
                ctx,
                n,
                "unchecked_null",
                conf,
                f"`{ctx.seg(inner)}` can return None and the result is dereferenced immediately. Not auto-patched:"
                " the correct fallback (default, early return, or error) depends on intent.",
                None,
            )
        )
    return out


# every augmented-assignment operator (the detector flags any ast.AugAssign)
_TRIG_RACE = _Trig(("+=", "-=", "*=", "/=", "%=", "<<=", ">>=", "&=", "|=", "^=", "@="))
_CONCURRENCY = ("threading", "concurrent", "multiprocessing", "asyncio", "gevent")


def _detect_race(ctx: _Ctx) -> list[_Finding]:
    out: list[_Finding] = []
    concurrent = any(v.startswith(_CONCURRENCY) for v in ctx.alias.values())
    for n in ctx.nodes:
        if not isinstance(n, ast.AugAssign):
            continue
        t = n.target
        fn = ctx.enclosing_function(n)
        if fn is not None and fn.name in ("__init__", "__post_init__", "setUp"):
            continue
        shared = (
            isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self"
        )
        if fn is not None and isinstance(t, ast.Name):
            shared = any(isinstance(g, ast.Global) and t.id in g.names for g in ast.walk(fn))
        if not shared or not (concurrent or isinstance(fn, ast.AsyncFunctionDef)):
            continue  # no threads/async in this file: a plain `self.x += 1` is not a race
        cur: ast.AST | None = ctx.parents.get(n)
        locked = False
        while cur is not None:
            if isinstance(cur, (ast.With, ast.AsyncWith)) and any(
                re.search(r"lock|semaphore|mutex", ctx.seg(i.context_expr), re.IGNORECASE)
                for i in cur.items
            ):
                locked = True
                break
            cur = ctx.parents.get(cur)
        if locked:
            continue
        out.append(
            _call_edits_finding(
                ctx,
                n,
                "race_condition",
                0.5,
                f"`{ctx.seg(n)}` is a read-modify-write on shared state with no lock. Not auto-patched: the lock"
                " must be created alongside the owning object (e.g. threading.Lock) and wrap every access.",
                None,
            )
        )
    return out


_DETECTORS: dict[str, tuple[Callable[[_Ctx], list[_Finding]], _Trig]] = {
    "sql_injection": (_detect_sql, _TRIG_SQL),
    "command_injection": (_detect_command, _TRIG_COMMAND),
    "deserialization": (_detect_deser, _TRIG_DESER),
    "path_traversal": (_detect_path, _TRIG_PATH),
    "hardcoded_credentials": (_detect_creds, _TRIG_CREDS),
    "unchecked_null": (_detect_null, _TRIG_NULL),
    "race_condition": (_detect_race, _TRIG_RACE),
    "unsafe_eval": (_detect_eval, _TRIG_EVAL),
    "weak_hash": (_detect_hash, _TRIG_HASH),
}
_PREFILTER = True  # internal switch: tests turn it off to prove the prefilter changes nothing


def _triggered(code: str) -> set[str]:
    """Detectors whose trigger tokens appear in ``code`` (all of them when the prefilter is off)."""
    if not _PREFILTER:
        return set(_DETECTORS)
    low = code.lower()
    return {
        n
        for n, (_, t) in _DETECTORS.items()
        if any(x in code for x in t.cs) or any(x in low for x in t.ci)
    }


def _detect_all(
    ctx: _Ctx, only: str | None = None, names: set[str] | None = None
) -> list[_Finding]:
    found: list[_Finding] = []
    for name, (fn, _) in _DETECTORS.items():
        if (only and name != only) or (names is not None and name not in names):
            continue
        try:
            found.extend(fn(ctx))
        except Exception as exc:  # noqa: BLE001 - a broken detector must not break the others
            logger.warning("Detector %s failed: %s", name, exc)
    found.sort(key=lambda f: (f.line, f.pattern))
    return found


# ── Inserted imports / helper ─────────────────────────────


def _after_line(ctx: _Ctx, node: ast.stmt) -> int:
    ln = node.end_lineno or node.lineno
    return ctx.starts[ln] if ln < len(ctx.starts) else len(ctx.code)


def _insertions(ctx: _Ctx, imports: set[str], helper: bool) -> list[Edit]:
    """Edits adding imports after the docstring/__future__ block and the helper after the imports."""
    body = ctx.tree.body
    idx = 0
    anchor: ast.stmt | None = None
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        anchor, idx = body[0], 1
    while idx < len(body):
        stmt = body[idx]
        if not (isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__"):
            break
        anchor, idx = stmt, idx + 1
    last_import = anchor
    while idx < len(body) and isinstance(body[idx], (ast.Import, ast.ImportFrom)):
        last_import, idx = body[idx], idx + 1

    if anchor is not None:
        import_off = _after_line(ctx, anchor)
    else:
        import_off = len(ctx.code)
        for i, line in enumerate(ctx.lines):
            if line.strip() and not line.lstrip().startswith("#"):
                import_off = ctx.starts[i]
                break
    helper_off = _after_line(ctx, last_import) if last_import is not None else import_off

    def fix_eof(off: int, text: str) -> str:
        return (
            "\n" + text
            if off == len(ctx.code) and ctx.code and not ctx.code.endswith("\n")
            else text
        )

    edits: list[Edit] = []
    if imports:
        text = "".join(f"import {m}\n" for m in sorted(imports))
        nxt = ctx.code[import_off:].split("\n", 1)[0]
        if nxt.strip() and not nxt.startswith(("import ", "from ")):
            text += "\n"
        edits.append(Edit(import_off, import_off, fix_eof(import_off, text)))
    if helper and not ctx.has_helper:
        tail = "" if helper_off >= len(ctx.code) else "\n\n"
        edits.append(Edit(helper_off, helper_off, fix_eof(helper_off, "\n\n" + _HELPER + tail)))
    return edits


def _apply(code: str, edits: list[Edit]) -> tuple[str, list[tuple[int, int, str]]] | None:
    """Splice non-overlapping edits; returns (new code, [(new_start, new_end, old_text)])."""
    ordered = sorted(edits, key=lambda e: (e.start, e.end))
    out: list[str] = []
    spans: list[tuple[int, int, str]] = []
    pos = 0
    n = 0
    for e in ordered:
        if e.start < pos:
            return None
        out.append(code[pos : e.start])
        n += e.start - pos
        spans.append((n, n + len(e.text), code[e.start : e.end]))
        out.append(e.text)
        n += len(e.text)
        pos = e.end
    out.append(code[pos:])
    return "".join(out), spans


# ── Verification ──────────────────────────────────────────


_AnyFunction = ast.FunctionDef | ast.AsyncFunctionDef


def _enclosing_function(ctx: _Ctx, line: int) -> tuple[_AnyFunction, str] | None:
    """Innermost (async) function whose span contains ``line``, with its dotted name."""
    found: tuple[_AnyFunction, str] | None = None
    scope: list[str] = []
    todo: list[ast.AST] = list(ctx.tree.body)
    while todo:
        n = todo.pop()
        if not isinstance(n, ast.stmt | ast.excepthandler | ast.match_case):
            continue
        first, last = getattr(n, "lineno", None), getattr(n, "end_lineno", None)
        if first is not None and not first <= line <= (last or first):
            continue  # nothing under a statement that does not hold the line can hold it
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            scope.append(n.name)
            if not isinstance(n, ast.ClassDef):
                found = n, ".".join(scope)
        todo.extend(ast.iter_child_nodes(n))
    return found


def _string_lines(code: str) -> set[int]:
    """1-based lines that continue a multi-line string: their indentation is part of the value."""
    return {
        line
        for n in ast.walk(ast.parse(code))
        if isinstance(n, ast.JoinedStr)
        or (isinstance(n, ast.Constant) and isinstance(n.value, str | bytes))
        for line in range(n.lineno + 1, (n.end_lineno or n.lineno) + 1)
    }


def _dedented(source: str, indent: str) -> str:
    """A method or nested function moved to column zero, string contents untouched."""
    lines = source.split("\n")
    # parse under a dummy block: the indented source alone is not valid Python
    keep = {n - 1 for n in _string_lines("if 1:\n" + source)} if indent else set()
    return "\n".join(
        x if i + 1 in keep else x.removeprefix(indent) for i, x in enumerate(lines, start=0)
    )


def _indented(source: str, indent: str) -> str:
    """Inverse of :func:`_dedented`."""
    keep = _string_lines(source) if indent else set()
    return "\n".join(
        x if i in keep or not x else indent + x for i, x in enumerate(source.split("\n"), start=1)
    )


def _top_ranges(ctx: _Ctx, body: list[ast.stmt] | None = None) -> list[tuple[int, int]]:
    ranges = []
    for n in ctx.tree.body if body is None else body:
        first = min([n.lineno] + [d.lineno for d in getattr(n, "decorator_list", [])])
        s = ctx.starts[first - 1]
        ranges.append((s, ctx.span(n)[1]))
    return ranges


def _verify(
    ctx: _Ctx,
    f: _Finding,
    edits: list[Edit],
    patched: str,
    spans: list[tuple[int, int, str]],
    before: int,
) -> dict[str, int]:
    """Run the three gate checks; returns {"compiles","pattern_removed","scope_preserved"}."""
    checks = {"compiles": 0, "pattern_removed": 0, "scope_preserved": 0}
    try:
        ptree = ast.parse(patched)
        compile(ptree, "<patched>", "exec")  # symtable/codegen errors that parsing alone misses
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return checks
    checks["compiles"] = 1
    pctx = _Ctx(patched, ptree)
    after = len(_detect_all(pctx, only=f.pattern))
    checks["pattern_removed"] = int(after < before)

    # Undo every splice: must reproduce the original byte-for-byte.
    undone: list[str] = []
    pos = 0
    for ns, ne, old in spans:
        undone.append(patched[pos:ns])
        undone.append(old)
        pos = ne
    undone.append(patched[pos:])
    if "".join(undone) != ctx.code:
        return checks

    # Untouched top-level statements must be AST-identical.
    inserted = [e for e in edits if e.start == e.end]
    edited_ranges = [(e.start, e.end) for e in edits if e.start != e.end]
    for ins_e in inserted:
        try:
            ast.parse(ins_e.text)
        except SyntaxError:
            return checks
    # Drop the inserted statements from the patched body; only same-kind candidates are dumped.
    p_nodes = list(ptree.body)
    for ins_e in inserted:
        for ins_n in ast.parse(ins_e.text).body:
            want = ast.dump(ins_n)
            for i, pn in enumerate(p_nodes):
                if (
                    type(pn) is type(ins_n)
                    and getattr(pn, "name", None) == getattr(ins_n, "name", None)
                    and ast.dump(pn) == want
                ):
                    del p_nodes[i]
                    break
            else:
                return checks
    ranges = _top_ranges(ctx)
    if len(p_nodes) != len(ranges):
        return checks
    p_ranges = _top_ranges(pctx, p_nodes)
    for (s, e), (ps, pe), on, pn in zip(ranges, p_ranges, ctx.tree.body, p_nodes, strict=True):
        touched = any(a < e and b > s or s < a < e for a, b in edited_ranges) or any(
            s < ins.start < e for ins in inserted
        )
        # Identical text of a top-level statement parses to an identical AST; dump only on a mismatch.
        if not touched and ctx.code[s:e] != patched[ps:pe] and ast.dump(on) != ast.dump(pn):
            return checks
    checks["scope_preserved"] = 1
    return checks


# ── Non-Python detection (regex only) ─────────────────────

_SQLW = r"(?:SELECT|INSERT|UPDATE|DELETE)"
_CRED = SECRET_MATCHER  # value must look like a real secret, not a storage key


class _Searcher(Protocol):
    def search(self, string: str) -> re.Match[str] | None: ...


_LANG_RULES: dict[str, list[tuple[str, _Searcher, str]]] = {
    "javascript": [
        (
            "sql_injection",
            re.compile(
                rf"\.(?:query|execute|raw)\s*\(\s*(?:`[^`\n]*\b{_SQLW}\b[^`\n]*\$\{{|[\"'][^\"'\n]*\b{_SQLW}\b[^\"'\n]*[\"']\s*\+)",
                re.I,
            ),
            "SQL built by interpolation; use placeholders.",
        ),
        (
            "command_injection",
            re.compile(r"\b(?:exec|execSync)\s*\(\s*(?:`[^`\n]{0,300}\$\{|[^)\n]{0,300}\+)"),
            "Shell command built from input; use execFile with an argv array.",
        ),
        (
            "deserialization",
            re.compile(r"node-serialize|\bunserialize\s*\("),
            "Unsafe deserialization library.",
        ),
        (
            "path_traversal",
            re.compile(r"\bfs\.\w+\s*\(\s*(?:req\.|[^,)\n]*(?:req\.(?:query|params|body)|\+))"),
            "File path from request data; resolve and confine it.",
        ),
        (
            "unsafe_eval",
            re.compile(r"\beval\s*\(\s*[^\"'`\s)]|\bnew\s+Function\s*\("),
            "Dynamic code execution.",
        ),
        (
            "weak_hash",
            re.compile(r"createHash\(\s*['\"](?:md5|sha1)['\"]"),
            "Weak hash; use sha256.",
        ),
    ],
    "java": [
        (
            "sql_injection",
            re.compile(
                rf"(?:executeQuery|executeUpdate|execute|prepareStatement|createQuery)\s*\(\s*\"[^\"\n]*\b{_SQLW}\b[^\"\n]*\"\s*\+",
                re.I,
            ),
            "SQL built by concatenation; use PreparedStatement parameters.",
        ),
        (
            "command_injection",
            re.compile(r"Runtime\.getRuntime\(\)\.exec\s*\(\s*[^\"\s]"),
            "Command built from input; use ProcessBuilder with an argv list.",
        ),
        (
            "deserialization",
            re.compile(r"new\s+ObjectInputStream\s*\(|\.readObject\s*\("),
            "Java deserialization of untrusted data.",
        ),
        (
            "path_traversal",
            re.compile(r"new\s+File(?:InputStream)?\s*\([^)\n]{0,300}(?:getParameter|\+)"),
            "File path from input; normalise and confine it.",
        ),
        (
            "weak_hash",
            re.compile(r"MessageDigest\.getInstance\(\s*\"(?:MD5|SHA-?1)\""),
            "Weak hash; use SHA-256.",
        ),
    ],
    "go": [
        (
            "sql_injection",
            re.compile(
                rf"(?:Query|Exec|QueryRow)(?:Context)?\s*\(\s*(?:[^,)\n]*,\s*)?(?:fmt\.Sprintf\(\s*)?\"[^\"\n]*\b{_SQLW}\b[^\"\n]*(?:%[sv]|\"\s*\+)",
                re.I,
            ),
            "SQL built by formatting; use $1 placeholders.",
        ),
        (
            "command_injection",
            re.compile(r"exec\.Command\(\s*\"(?:sh|bash)\"\s*,\s*\"-c\""),
            "Shell invoked with a string; pass argv directly.",
        ),
        (
            "path_traversal",
            re.compile(
                r"os\.(?:Open|ReadFile)\(\s*[^)\n]{0,300}(?:r\.URL|FormValue|\.Query\(\)|\+)"
            ),
            "File path from request data; clean and confine it.",
        ),
        ("weak_hash", re.compile(r"\b(?:md5|sha1)\.(?:New|Sum)\("), "Weak hash; use sha256."),
    ],
}
_LANG_RULES["typescript"] = _LANG_RULES["javascript"]
_COMMENT = re.compile(r"^\s*(?://|#|\*|/\*)")
_LANG_ALIASES = {
    "py": "python", "js": "javascript", "jsx": "javascript", "mjs": "javascript",
    "ts": "typescript", "tsx": "typescript", "golang": "go",
}  # fmt: skip


def _line_findings(
    code: str, rules: Sequence[tuple[str, _Searcher, str]], desc_prefix: str = ""
) -> list[_Finding]:
    out: list[_Finding] = []
    seen: set[tuple[str, int]] = set()
    for i, line in enumerate(code.split("\n"), 1):
        if _COMMENT.match(line):
            continue
        for name, rx, desc in rules:
            if (name, i) not in seen and rx.search(line):
                seen.add((name, i))
                out.append(
                    _Finding(
                        name, i, i, 0.4, f"{desc_prefix}{desc} Detection only; no automatic patch."
                    )
                )
    return out


def _generic_findings(code: str, language: str) -> list[_Finding]:
    rules = list(_LANG_RULES.get(language, []))
    rules.append(
        (
            "hardcoded_credentials",
            _CRED,
            "Credential literal in source; load it from the environment or a secret store.",
        )
    )
    return _line_findings(code, rules)


def _python_fallback(code: str) -> list[_Finding]:
    """Regex detection for Python that does not parse; never produces a patch."""
    rules = [(r.name, r.detector, r.description + ".") for r in PATTERNS]
    found = _line_findings(code, rules, "Source does not parse. ")
    first: dict[str, _Finding] = {}
    for f in found:
        first.setdefault(f.pattern, f)
    for f in first.values():
        f.confidence = _RULES[f.pattern].confidence
    return list(first.values())


# ── Generator ─────────────────────────────────────────────


def _snippet(code: str, starts: list[int], line: int, end_line: int) -> tuple[int, int]:
    """Character range of lines [line-2, end_line+2]."""
    lo = max(1, line - 2)
    hi = min(len(starts), end_line + 2)
    a = starts[lo - 1]
    b = starts[hi] if hi < len(starts) else len(code)
    return a, b


def _map(off: int, edits: list[Edit], end: bool) -> int:
    shift = 0
    for e in edits:
        if e.end <= off and not (end and e.start == e.end == off):
            shift += len(e.text) - (e.end - e.start)
    return off + shift


# whitespace, line continuations, comments; possessive so runs of `#` can't backtrack
_GAP_RX = r"(?:[ \t\r\n\f\\]++|#[^\n]*+)*+"
_AFTER_CALL = re.compile(r"(?:[ \t\r\n\f\\)]++|#[^\n]*+)*+")  # `(d.get(k)).x`: skip `)` too
_NULL_CALL = re.compile(rf"(?:\.{_GAP_RX}get|match|search){_GAP_RX}\(")
_NULL_ALIAS = re.compile(r"\b(?:match|search|fullmatch)\s+as\b")  # from re import match as m


def _maybe_null(code: str) -> bool:
    """Could `_detect_null` fire? True when a `.get(`/`match(`/`search(` call is followed by `.`.

    Scans each call's arguments (skipping simple string literals and comments) to its closing
    paren. Anything it cannot scan cheaply (triple quotes, f-strings, unbalanced) answers True,
    so this never hides a finding; it only spares the AST for the ~95% of files without one.
    """
    if _NULL_ALIAS.search(code):
        return True
    n = len(code)
    for m in _NULL_CALL.finditer(code):
        i, depth = m.end(), 1
        while i < n and depth:
            ch = code[i]
            if ch in "\"'":
                pre = code[max(0, i - 2) : i]
                if code.startswith(ch * 3, i) or "f" in pre.lower() and pre[-1:].isalpha():
                    return True
                j = i + 1
                while j < n and code[j] != ch:
                    if code[j] == "\n":
                        return True
                    j += 2 if code[j] == "\\" else 1
                i = j + 1
            elif ch == "#":
                e = code.find("\n", i)
                i = n if e < 0 else e
            else:
                depth += (ch == "(") - (ch == ")")
                i += 1
        gap = _AFTER_CALL.match(code, i)  # matches the empty string, so never None
        if depth or code.startswith(".", gap.end() if gap else i):
            return True
    return False


_RACE_WORDS = (*_CONCURRENCY, "async")
LLM_FILE_BUDGET_S = 300.0  # per generate(): after this no more LLM calls are made
_GATE_KEYS = ("compiles", "pattern_removed", "scope_preserved")


@dataclass
class _LlmState:
    """Per-generate() LLM budget: a deadline and the functions already asked about."""

    deadline: float
    tried: set[int] = field(default_factory=set)


# Modules a patch may start using without importing them: each name means only the stdlib module
# when used as ``name.attribute`` (``datetime`` and the like are ambiguous, so not listed).
_STDLIB_IMPORTS = frozenset(
    {"ast", "base64", "hashlib", "hmac", "html", "ipaddress", "json", "os", "pathlib", "re"}
    | {"secrets", "shlex", "shutil", "sqlite3", "subprocess", "sys", "tempfile", "uuid"}
)
_GATE_WHY = {
    "gate compiles": "the file no longer compiles",
    "gate pattern_removed": "the finding is still reported",
    "gate scope_preserved": "code outside the function changed",
}


def _missing_imports(patched: str, name: str, names: set[str]) -> set[str] | None:
    """``names`` when every one is a stdlib module used as one in function ``name``, else None."""
    attrs: dict[str, set[str]] = {n: set() for n in names}
    bases: set[int] = set()
    for node in ast.walk(ast.parse(patched)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in attrs:
                attrs[node.value.id].add(node.attr)
                bases.add(id(node.value))
        elif isinstance(node, ast.Name) and node.id in attrs and id(node) not in bases:
            return None  # walk() yields an attribute before its base: this use is bare
    for module, used in attrs.items():
        if module not in _STDLIB_IMPORTS or not used:
            return None
        if not all(hasattr(importlib.import_module(module), a) for a in used):
            return None
    return names


def _header(fn: _AnyFunction) -> list[str]:
    """Everything of a def but its body, comparable across parses."""
    parts = [fn.args, fn.returns, *fn.decorator_list, *getattr(fn, "type_params", [])]
    return [type(fn).__name__, fn.name] + [ast.dump(p) if p else "" for p in parts]


def _reply_body(reply: str, fn: _AnyFunction, module: ast.Module) -> tuple[str, str]:
    """(body text at column zero, "") of a model reply, or ("", why not).

    A whole-function reply is accepted only with the original header, and beside it only imports
    the file already has (or a plain stdlib one, which is added back if the body needs it).
    """
    lead = reply[: len(reply) - len(reply.lstrip(" \t"))]
    text = (_dedented(reply, lead) if lead else reply).rstrip("\n")
    tree = ast.parse(text)
    defs = [n for n in tree.body if isinstance(n, _AnyFunction) and n.name == fn.name]
    if not defs:
        return text, ""
    if len(defs) != 1 or _header(defs[0]) != _header(fn):
        return "", "reply changes the def header"
    have = {
        (getattr(n, "module", None), getattr(n, "level", 0), a.name, a.asname)
        for n in ast.walk(module)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in n.names
    }
    have |= {(None, 0, m, None) for m in _STDLIB_IMPORTS}
    for node in tree.body:
        if node is defs[0]:
            continue
        if not isinstance(node, ast.Import | ast.ImportFrom) or any(
            (getattr(node, "module", None), getattr(node, "level", 0), a.name, a.asname) not in have
            for a in node.names
        ):
            return "", "reply has code outside the function"
    lines = text.split("\n")
    first = defs[0].body[0]
    if lines[first.lineno - 1][: first.col_offset].strip():
        return "", "body shares a line with the def"
    start = first.lineno - 1
    while lines[start - 1].strip().startswith("#") or not lines[start - 1].strip():
        start -= 1  # comments between the header and the first statement are part of the body
    body = "\n".join(lines[start : defs[0].end_lineno])
    indent = lines[first.lineno - 1][: first.col_offset]
    return _dedented(body, indent).strip("\n"), ""


def _still_reported(patched: str, pattern: str, function: str) -> bool:
    """True when ``pattern`` is still found inside ``function`` (dotted name) of ``patched``."""
    ctx = _Ctx(patched, ast.parse(patched))
    return any(
        (at := _enclosing_function(ctx, x.line)) is not None and at[1] == function
        for x in _detect_all(ctx, only=pattern)
    )


def _new_findings(ctx: _Ctx, patched: str) -> list[str]:
    """Patterns the patched file has more findings of than the original."""
    try:
        after = _Ctx(patched, ast.parse(patched))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return ["unparseable"]
    old = Counter(x.pattern for x in _detect_all(ctx))
    new = Counter(x.pattern for x in _detect_all(after))
    return sorted(p for p, n in new.items() if n > old[p])


def decode_source(raw: bytes) -> str:
    """File bytes as the generator needs them: no BOM (it breaks the parse), universal newlines."""
    return raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


class PatchGenerationError(RuntimeError):
    """The generator itself failed; says nothing about whether the code is clean."""


class PatchGenerator:
    """Detects risk patterns and emits verified patch candidates."""

    def _findings(
        self, code: str, language: str, skip: frozenset[str] = frozenset()
    ) -> tuple[_Ctx | None, list[_Finding]]:
        lang = _LANG_ALIASES.get(language.lower(), language.lower())
        if lang != "python":
            return None, [f for f in _generic_findings(code, lang) if f.pattern not in skip]
        names = _triggered(code) - skip
        if not names:  # no trigger token: no detector can match
            return None, []
        try:
            tree = ast.parse(code)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return None, [f for f in _python_fallback(code) if f.pattern not in skip]
        # Parsed OK: drop detectors whose structural precondition is textually absent
        # (an Attribute on a Call needs `).`; AugAssign findings need threads or async).
        if "unchecked_null" in names and _PREFILTER and not _maybe_null(code):
            names.discard("unchecked_null")
        if "race_condition" in names and not any(w in code for w in _RACE_WORDS):
            names.discard("race_condition")
        if not names:
            return None, []
        ctx = _Ctx(code, tree)
        return ctx, _detect_all(ctx, names=names)

    def generate(
        self,
        code: str,
        *,
        file_path: str | None = None,
        language: str = "python",
        skip: frozenset[str] = frozenset(),
    ) -> list[PatchCandidate]:
        """Findings for ``code`` minus the ``skip`` patterns; each is diffed against the original.

        Raises PatchGenerationError on an internal failure, so a crash never reads as clean code.
        """
        try:
            return self._generate(code, file_path, language, skip)
        except Exception as exc:  # noqa: BLE001 - one typed error for any internal failure
            raise PatchGenerationError(f"{type(exc).__name__}: {exc}") from exc

    def _generate(
        self, code: str, file_path: str | None, language: str, skip: frozenset[str]
    ) -> list[PatchCandidate]:
        ctx, findings = self._findings(code, language, skip)
        if not findings:
            return []
        starts = [0] + [m.end() for m in re.finditer("\n", code)]
        counts = Counter(f.pattern for f in findings)
        llm = _LlmState(time.monotonic() + LLM_FILE_BUDGET_S)
        out: list[PatchCandidate] = []
        for f in findings:
            a, b = _snippet(code, starts, f.line, f.end_line)
            cand = PatchCandidate(
                pattern=f.pattern,
                original=code[a:b].rstrip("\n"),
                patched="",
                confidence=round(f.confidence, 2),
                line=f.line,
                end_line=f.end_line,
                description=f.description,
                file_path=file_path,
            )
            if ctx is not None and f.edits:
                self._attach_patch(ctx, f, cand, counts[f.pattern], (a, b))
            if ctx is not None and not cand.verified:
                alt, _ = self._llm_candidate(ctx, f, cand, counts[f.pattern], (a, b), llm)
                if alt is not None:
                    cand = alt
            out.append(cand)
        return out

    def _attach_patch(
        self, ctx: _Ctx, f: _Finding, cand: PatchCandidate, before: int, region: tuple[int, int]
    ) -> None:
        edits = f.edits + _insertions(ctx, set(f.imports), f.helper)
        applied = _apply(ctx.code, edits)
        if applied is None:
            cand.description += " (edit conflict; not patched)"
            return
        patched, spans = applied
        checks = _verify(ctx, f, edits, patched, spans, before)
        cand.test_results = dict(checks)
        if not checks["compiles"]:
            return
        cand.verified = all(checks.values()) and not f.caveat
        if f.caveat:
            cand.description += f" {f.caveat}"
        cand.patched_file = patched
        self._property_check(ctx, f, cand, patched)
        cand.edits = f.edits
        cand.imports = f.imports
        cand.needs_helper = f.helper
        lo, hi = _map(region[0], edits, False), _map(region[1], edits, True)
        cand.patched = patched[lo:hi].rstrip("\n")
        name = cand.file_path or "source.py"
        old = (ctx.code if ctx.code.endswith("\n") else ctx.code + "\n").splitlines(keepends=True)
        new = (patched if patched.endswith("\n") else patched + "\n").splitlines(keepends=True)
        cand.diff = "".join(difflib.unified_diff(old, new, f"a/{name}", f"b/{name}"))
        if f.imports:
            cand.description += f" Adds: {', '.join('import ' + m for m in f.imports)}."

    @staticmethod
    def _property_check(ctx: _Ctx, f: _Finding, cand: PatchCandidate, patched: str) -> None:
        """Opt-in differential check of a verified patch; a behaviour change un-verifies it."""
        # An LLM patch is judged in _llm_candidate, after its gates, whatever its pattern.
        if not cand.verified or not get_settings().property_checks or cand.test_results is None:
            return
        if cand.source == "llm":
            return
        found = _enclosing_function(ctx, f.line)
        # Hash, eval, deserializer and secret fixes change behaviour on purpose: nothing to compare.
        same = f.pattern in _BEHAVIOUR_PRESERVING
        if not same:
            result = "skipped: this fix changes behaviour on purpose"
        elif found is None:
            result = "skipped: module level, no function to run"
        else:  # the dotted name: never judge a method by a module function of the same name
            result = property_check.check(ctx.code, patched, found[1])
        cand.test_results["property_check"] = result
        if result.startswith("failed"):
            cand.verified = False
            cand.description += " Property check: patched function behaves differently."

    def _llm_candidate(
        self,
        ctx: _Ctx,
        f: _Finding,
        base: PatchCandidate,
        before: int,
        region: tuple[int, int],
        llm: _LlmState,
    ) -> tuple[PatchCandidate | None, str]:
        """Local-LLM rewrite of the enclosing function's body, with one repair round.

        The original def line and decorators are kept, so the signature cannot change. An
        answer is rejected unless the file compiles, every new name resolves (a missing stdlib
        import is added), the finding's pattern is no longer reported in the function and no new
        finding appears. It is ``verified`` only when the opt-in property check also passed
        (equal behaviour on inputs that reach no sink); otherwise it stays an unverified
        suggestion. A rejected answer is sent back once with the check it failed.
        The second value says why there is no candidate ("" when there is one).
        """
        found = _enclosing_function(ctx, f.line)
        if found is None:
            return None, "module level: no function to rewrite"
        if not llm_patch.enabled():
            return None, "LLM patches disabled"
        fn = found[0]
        if id(fn) in llm.tried:  # one repair round at most, and once per function
            return None, "function already sent once (one call per function)"
        if llm.deadline - time.monotonic() <= 0:  # bounded per file
            return None, "out of time for this file"
        llm.tried.add(id(fn))
        cand, why, reply = self._llm_attempt(ctx, f, base, before, region, found, llm, "")
        if cand is not None or reply is None or llm.deadline - time.monotonic() <= 0:
            return cand, why
        feedback = f"{reply}\n\nFailed check: {why}. {_GATE_WHY.get(why, '')}".rstrip()
        cand, why, _ = self._llm_attempt(ctx, f, base, before, region, found, llm, feedback)
        if cand is not None and cand.test_results is not None:
            cand.test_results["repaired"] = 1
        return cand, why

    def _llm_attempt(
        self,
        ctx: _Ctx,
        f: _Finding,
        base: PatchCandidate,
        before: int,
        region: tuple[int, int],
        found: tuple[_AnyFunction, str],
        llm: _LlmState,
        feedback: str,
    ) -> tuple[PatchCandidate | None, str, str | None]:
        """One request and its checks: (candidate, why not, the model's answer)."""
        fn, name = found
        s, e = _top_ranges(ctx, [fn])[0]
        indent = ctx.code[s : s + fn.col_offset]
        if indent.strip():  # `class A: def f(self): ...` on one line: no block to replace
            return None, "one-line class definition", None
        start = _top_ranges(ctx, fn.body[:1])[0][0]
        body_indent = ctx.code[start : start + fn.body[0].col_offset]
        if body_indent.strip():
            return None, "body shares a line with the def", None
        source = _dedented(ctx.code[s:e], indent)
        reply = llm_patch.suggest(
            f.pattern,
            f.description,
            source,
            timeout=llm.deadline - time.monotonic(),
            feedback=feedback,
        )
        if reply is None:
            return None, "no reply (error or timeout)", None
        try:
            text, why = _reply_body(reply, fn, ctx.tree)
            body = ast.parse(text).body
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return None, "reply is not Python", reply
        if why:
            return None, why, reply
        if not body:
            return None, "reply has no statements", reply
        if any(isinstance(n, _AnyFunction) and n.name == fn.name for n in body):
            return None, "body redefines the function", reply
        edit = Edit(start, e, _indented(text, body_indent))
        applied = _apply(ctx.code, [edit])
        assert applied is not None  # a single edit cannot overlap
        try:
            compile(applied[0], "<patched>", "exec")
            new = property_check.unbound_names(applied[0], name)
        except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
            return None, f"gate compiles: {exc}", reply
        new -= property_check.unbound_names(ctx.code, name)
        imports = _missing_imports(applied[0], name, new)
        if imports is None:
            return None, f"unresolved name: {', '.join(sorted(new))}", reply
        cand = PatchCandidate(**{**base.__dict__, "source": "llm"})
        fin = _Finding(
            f.pattern,
            f.line,
            f.end_line,
            f.confidence,
            f.description,
            [edit],
            imports=tuple(sorted(imports)),
        )
        self._attach_patch(ctx, fin, cand, before, region)
        checks = cand.test_results or {}
        failed = next((k for k in _GATE_KEYS if not checks.get(k)), None)
        if failed or not cand.patched_file:
            return None, f"gate {failed}" if failed else "edit did not apply", reply
        if _still_reported(cand.patched_file, f.pattern, name):
            return None, "finding still reported in the function", reply
        if added := _new_findings(ctx, cand.patched_file):
            return None, f"introduces new finding: {', '.join(added)}", reply
        result = "skipped: property checks are off"
        if get_settings().property_checks:
            result = property_check.check(ctx.code, cand.patched_file, name)
        checks["property_check"] = result
        cand.test_results = checks
        if result.startswith("failed"):
            return None, f"property check {result}", reply
        cand.verified = result == "passed"
        if not cand.verified:
            cand.description += " LLM suggestion: needs review (not verified)."
        return cand, "", reply

    def apply_all(self, code: str, candidates: list[PatchCandidate]) -> str:
        """Apply every verified, non-overlapping candidate to ``code``; the result always compiles."""
        try:
            tree = ast.parse(code)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            return code
        ctx = _Ctx(code, tree)
        chosen: list[PatchCandidate] = []
        result = code
        for cand in sorted((c for c in candidates if c.verified and c.edits), key=lambda c: c.line):
            trial = chosen + [cand]
            edits = [e for c in trial for e in c.edits]
            edits += _insertions(
                ctx, {m for c in trial for m in c.imports}, any(c.needs_helper for c in trial)
            )
            applied = _apply(code, edits)
            if applied is None:
                continue
            try:
                compile(applied[0], "<patched>", "exec")
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
            chosen, result = trial, applied[0]
        return result


_generator: PatchGenerator | None = None


def get_patch_generator() -> PatchGenerator:
    """Process-wide PatchGenerator."""
    global _generator
    if _generator is None:
        _generator = PatchGenerator()
    return _generator
