"""Intra-function taint: is a security sink's argument attacker-influenced? (unknown => tainted)."""

from __future__ import annotations

import ast
import functools
import re
import textwrap
from collections.abc import Iterator

# Request-flow sinks: reported only when the argument provably derives from a request source
# (Flask/Django `request`, Express `req`, BaseHTTPRequestHandler); otherwise the signal is dropped.
REQUEST_SINKS = frozenset(
    {
        "file_inclusion", "ssrf", "open_redirect", "ssti", "xss", "xxe",
        "header_injection", "nosql_injection", "dom_xss",
    }
)  # fmt: skip
SINKS = REQUEST_SINKS | {
    "eval_call", "exec_call", "os_system", "shell_true", "sql_format", "sql_concat",
    "pickle_load", "yaml_unsafe_load", "path_traversal", "js_dynamic_code",
    "js_child_process", "c_system", "java_exec", "go_exec_command", "rust_command",
    "js_deserialize", "shell_c", "template_write",
}  # fmt: skip
# The one definition of the DOM HTML sinks: the signal regexes and `constant_html_writes`
# are both built from these names, so the literal-only proof never knows fewer sinks.
_HTML_PROPS = r"innerHTML|outerHTML"
_HTML_CALLS = r"document\.write(?:ln)?|insertAdjacentHTML"
_HTML_JSX = "dangerouslySetInnerHTML"
_HTML_PROP_WRITE = rf"\.(?:{_HTML_PROPS})\s*=(?!=)"
INNER_HTML_RX = rf"{_HTML_PROP_WRITE}|\bdocument\.write\s*\(|\b{_HTML_JSX}\b"
DOM_XSS_RX = rf"{_HTML_PROP_WRITE}|\b(?:{_HTML_CALLS})\s*\("
# Sinks whose regex is only a pre-filter: no qualifying call in the AST means no finding.
_AST_CONFIRMED = frozenset({"shell_c", "template_write"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_JINJA_RX = re.compile(r"\{%-?\s*(?:extends|block|include|if|for|set|macro|import)\b")
CONSTANT_FACTOR = 0.35  # constant-only sinks become a below-gate "hygiene" finding

_PATH_FNS = frozenset({"open", "join", "Path", "File", "readFile"})


def _dotted(n: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(n, ast.Attribute):
        parts.append(n.attr)
        n = n.value
    if isinstance(n, ast.Name):
        parts.append(n.id)
    return ".".join(reversed(parts))


def _params(nodes: list[ast.AST]) -> set[str]:
    return {
        a.arg
        for n in nodes
        if isinstance(n, ast.arguments)
        for a in (*n.posonlyargs, *n.args, *n.kwonlyargs, n.vararg, n.kwarg)
        if a is not None
    }


def _is_const(e: ast.AST, const: set[str]) -> bool:
    """True only when ``e`` is provably built from literals and constant names.

    Recall over precision: attributes (``self.cmd``), calls, subscripts and unknown
    lowercase names are treated as attacker-influenced, so real injections never hide.
    """
    if isinstance(e, ast.Constant):
        return True
    if isinstance(e, ast.Name):
        return e.id in const
    if isinstance(e, ast.JoinedStr):
        return all(_is_const(v, const) for v in e.values)
    if isinstance(e, ast.FormattedValue):
        return _is_const(e.value, const)
    if isinstance(e, ast.BinOp):
        return _is_const(e.left, const) and _is_const(e.right, const)
    if isinstance(e, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_const(x, const) for x in e.elts)
    if isinstance(e, ast.Starred):
        return _is_const(e.value, const)
    return False


def _const_names(nodes: list[ast.AST]) -> set[str]:
    """Names whose every binding in the function is a constant expression.

    UPPER_CASE names never bound locally are treated as module constants.
    Parameters and loop/with targets are never constant.
    """
    params = _params(nodes)
    bindings: dict[str, list[ast.AST | None]] = {}
    for n in nodes:
        pairs: list[tuple[ast.expr, ast.expr | None]]
        if isinstance(n, ast.Assign):
            pairs = [(t, n.value) for t in n.targets]
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr, ast.AugAssign)) and n.value is not None:
            pairs = [(n.target, n.value)]
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            pairs = [(n.target, None)]  # iteration values are unknown
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            pairs = [(i.optional_vars, None) for i in n.items if i.optional_vars]
        else:
            continue
        for target, value in pairs:
            simple = isinstance(target, ast.Name)
            for x in ast.walk(target):
                if isinstance(x, ast.Name):
                    bindings.setdefault(x.id, []).append(value if simple else None)
    used = {n.id for n in nodes if isinstance(n, ast.Name)}
    const = {u for u in used if u.isupper() and u not in bindings and u not in params}
    candidates = {k: v for k, v in bindings.items() if k not in params}
    changed = True
    while changed:  # fixpoint: a name is constant once all its bindings are
        changed = False
        for name, values in candidates.items():
            if name not in const and all(v is not None and _is_const(v, const) for v in values):
                const.add(name)
                changed = True
    return const


def _sink_args(kind: str, call: ast.Call) -> list[ast.expr] | None:
    """Argument expressions deciding the sink, or None if `call` is not this sink."""
    name, last = _dotted(call.func), _dotted(call.func).rsplit(".", 1)[-1]
    first = call.args[:1] + [k.value for k in call.keywords if k.arg == "args"]
    rest = [*call.args, *(k.value for k in call.keywords)]
    if kind == "eval_call" and name == "eval" or kind == "exec_call" and name == "exec":
        return first
    if kind == "os_system" and name in ("os.system", "os.popen"):
        return first
    if kind == "shell_true" and name.startswith("subprocess."):
        shell = any(
            k.arg == "shell" and isinstance(k.value, ast.Constant) and k.value.value is True
            for k in call.keywords
        )
        return first if shell else None
    if kind == "pickle_load" and last in ("load", "loads") and name.split(".")[0] in (
        "pickle", "cPickle", "marshal", "dill"
    ):  # fmt: skip
        return first
    if kind == "yaml_unsafe_load" and name == "yaml.load":
        return first
    if kind == "sql_format" and last in ("execute", "executemany", "RawSQL"):
        return first  # bound parameters (2nd arg) are safe by design
    if kind == "sql_format" and last == "extra":  # Django QuerySet.extra(where=[...])
        return [
            k.value for k in call.keywords if k.arg in ("where", "select", "tables", "order_by")
        ]
    if kind == "shell_c" and name.startswith(("subprocess.", "os.exec", "os.spawn")):
        argv = next((a for a in call.args if isinstance(a, (ast.List, ast.Tuple))), None)
        if argv is None or len(argv.elts) < 3:
            return None  # later elements are $0, $1, ... (data, never parsed by the shell)
        prog, flag = argv.elts[0], argv.elts[1]
        if (
            isinstance(prog, ast.Constant)
            and str(prog.value).rsplit("/", 1)[-1] in _SHELLS
            and isinstance(flag, ast.Constant)
            and flag.value == "-c"
        ):
            return argv.elts[2:3]
        return None
    if kind == "path_traversal" and last in _PATH_FNS:
        return rest
    return None


_ROUTE_DECOS = frozenset({"route", "get", "post", "put", "delete", "patch"})
_SELF_SOURCES = frozenset({"self.path", "self.headers", "self.rfile"})
_HTML_RX = re.compile(r"<[A-Za-z/!]")
_REQ_CALLS = ("requests.", "httpx.")


_SANITIZERS = frozenset(
    {
        "secure_filename", "escape", "quote", "quote_plus", "int", "float", "basename",
    }
)  # fmt: skip
# HTML escapers only make data safe for markup, not for paths/URLs/headers (Django, bleach).
_HTML_SANITIZERS = frozenset({"conditional_escape", "format_html", "format_html_join"})
_SAFE_ATTRS = frozenset({"request.method"})  # server-validated verb, not attacker text
# Calls whose output is an encoded token (base64url): no CR/LF, quotes or path separators.
_SAFE_CALLS = frozenset({"jwt.encode"})
# Server-set account fields; username, email and profile text are user-chosen.
_USER_SAFE = frozenset({"id", "pk", "is_authenticated", "is_staff", "is_superuser", "is_active"})
_APP_ROOT_DIRS = (".", "", "./")
_ALLOW_CHECKS = frozenset({"url_has_allowed_host_and_scheme", "is_safe_url"})
_TYPED_PARAM = re.compile(r"<(?:int|float|uuid):(\w+)>")  # Flask/Werkzeug converters
_JS_HTML_SANITIZER = re.compile(
    r"(?:\b(?:escape\w*|encodeURI\w*|parseInt|parseFloat|Number|sanitize\w*)|DOMPurify\.sanitize"
    r"|\bhe\.encode)\s*\([^()]*\)"
)


def _taints(e: ast.AST, tainted: set[str], html: bool = False) -> bool:
    """True when ``e`` reads a request source or a name derived from one (sanitizers cut flow).

    ``html``: the value lands in markup, so HTML escapers also cut flow.
    """
    if isinstance(e, ast.Call):
        name = _dotted(e.func)
        last = name.rsplit(".", 1)[-1]
        if (
            last in _SANITIZERS
            or name in _SAFE_CALLS
            or html
            and (last in _HTML_SANITIZERS or name == "bleach.clean")
        ):
            return False
    if isinstance(e, ast.Name):
        return e.id == "request" or e.id in tainted
    if isinstance(e, ast.Attribute) and (
        _dotted(e) in _SAFE_ATTRS or _dotted(e) in {f"request.user.{a}" for a in _USER_SAFE}
    ):
        return False
    if isinstance(e, ast.Attribute) and _dotted(e) in _SELF_SOURCES:
        return True
    return any(_taints(c, tainted, html) for c in ast.iter_child_nodes(e))


def _tainted_names(nodes: list[ast.AST], seed: frozenset[str] = frozenset()) -> set[str]:
    """Names (transitively) assigned from request data; route-handler parameters count too."""
    tainted: set[str] = set(seed)
    for f in nodes:
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            _dotted(d.func if isinstance(d, ast.Call) else d).rsplit(".", 1)[-1] in _ROUTE_DECOS
            or _dotted(d.func if isinstance(d, ast.Call) else d).startswith("router.")
            for d in f.decorator_list
        ):
            typed = {  # `<int:uid>` is converted before the handler runs: not attacker text
                m
                for d in f.decorator_list
                if isinstance(d, ast.Call)
                for a in d.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
                for m in _TYPED_PARAM.findall(a.value)
            }
            params = (*f.args.posonlyargs, *f.args.args, *f.args.kwonlyargs)
            tainted |= {a.arg for a in params} - typed
    pairs: list[tuple[ast.AST, ast.AST]] = []
    for n in nodes:
        if isinstance(n, ast.Assign):
            pairs += [(t, n.value) for t in n.targets]
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr, ast.AugAssign)) and n.value is not None:
            pairs.append((n.target, n.value))
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            pairs.append((n.target, n.iter))
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            pairs += [(i.optional_vars, i.context_expr) for i in n.items if i.optional_vars]
    changed = True
    while changed:
        changed = False
        for target, value in pairs:
            if _taints(value, tainted):
                new = {x.id for x in ast.walk(target) if isinstance(x, ast.Name)} - tainted
                tainted |= new
                changed = changed or bool(new)
    return tainted


def _app_root(args: list[ast.expr]) -> bool:
    """`"."`, `os.getcwd()` or `app.root_path` as a served directory."""
    if not args:
        return False
    a = args[0]
    if isinstance(a, ast.Constant):
        return a.value in _APP_ROOT_DIRS
    return _dotted(a.func if isinstance(a, ast.Call) else a).endswith(("getcwd", "root_path"))


def _internal_url(c: ast.Call) -> bool:
    """`redirect(url_for("view", ...))` / `reverse("view")`: the target is a fixed app route."""
    a = c.args[0] if c.args else None
    return (
        isinstance(a, ast.Call)
        and isinstance(a.func, ast.Name)
        and a.func.id in ("url_for", "reverse")
        and bool(a.args)
        and isinstance(a.args[0], ast.Constant)
    )


def _is_html(e: ast.AST) -> bool:
    return (
        isinstance(e, ast.Constant) and isinstance(e.value, str) and bool(_HTML_RX.search(e.value))
    )


def _html_built(e: ast.AST, t: set[str]) -> bool:
    """Is ``e`` one string-building step that mixes an HTML literal with request data?

    `Markup('<b>{}</b>').format(x)` and `Markup(..) % x` escape ``x``: only plain literals count.
    """

    def tainted(x: ast.AST) -> bool:
        return _taints(x, t, html=True)

    parts: list[ast.AST] = []
    if isinstance(e, ast.JoinedStr):
        return any(_is_html(v) for v in e.values) and any(
            isinstance(v, ast.FormattedValue) and tainted(v.value) for v in e.values
        )
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Mod):
        return _is_html(e.left) and tainted(e.right)
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
        todo: list[ast.AST] = [e]
        while todo:  # flatten the `a + b + c` chain
            n = todo.pop()
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
                todo += [n.left, n.right]
            else:
                parts.append(n)
    elif isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute):
        if e.func.attr == "format":
            args = [*e.args, *(k.value for k in e.keywords)]
            return _is_html(e.func.value) and any(tainted(a) for a in args)
        if e.func.attr == "join" and e.args and isinstance(e.args[0], (ast.List, ast.Tuple)):
            parts = list(e.args[0].elts)  # ''.join(['<p>', q, '</p>'])
    return any(_is_html(x) for x in parts) and any(tainted(x) for x in parts)


def _request_verdict(
    kind: str,
    tree: ast.AST,
    const: set[str],
    nodes: list[ast.AST],
    calls: list[ast.Call],
    t: set[str],
) -> bool:
    """True when a request-flow sink of ``kind`` receives attacker-controlled data."""

    def arg(c: ast.Call, i: int = 0, kw: str = "") -> bool:
        vals = c.args[i : i + 1] + [k.value for k in c.keywords if k.arg == kw and kw]
        return any(_taints(v, t) for v in vals)

    def last(c: ast.Call) -> str:
        return _dotted(c.func).rsplit(".", 1)[-1]

    if kind == "file_inclusion":
        return any(
            (_dotted(c.func) in ("open", "io.open") and arg(c))
            or (last(c) == "send_file" and arg(c))
            # werkzeug safe_joins the filename: risky when the directory is user-chosen, or is
            # the app root (the filename then reaches source, .env, the DB)
            or (last(c) == "send_from_directory" and arg(c, 0, "directory"))
            or (last(c) == "send_from_directory" and _app_root(c.args[:1]) and arg(c, 1, "path"))
            for c in calls
        )
    if kind == "ssrf":
        return any(
            (_dotted(c.func).startswith(_REQ_CALLS) or last(c) == "urlopen") and arg(c, 0, "url")
            for c in calls
        )
    if kind == "open_redirect":
        return any(
            (last(c) in ("redirect", "HttpResponseRedirect") and arg(c) and not _internal_url(c))
            or (last(c) == "send_header" and _is_header(c, "location") and arg(c, 1))
            for c in calls
        )
    if kind == "ssti":
        renders = any(last(c) in ("render", "render_async", "stream") for c in calls)
        return any(
            (last(c) == "render_template_string" and c.args and not _is_const(c.args[0], const))
            # jinja2/mako Template(src).render(): string.Template has no render
            or (
                last(c) in ("Template", "from_string")
                and _dotted(c.func) != "string.Template"
                and renders
                and arg(c, 0, "source")
            )
            or (
                isinstance(c.func, ast.Attribute)
                and c.func.attr == "format"
                and _taints(c.func.value, t)
            )
            for c in calls
        )
    if kind == "header_injection":
        return any(
            isinstance(n, ast.Assign)
            and any(
                isinstance(x, ast.Subscript) and _dotted(x.value).endswith("headers")
                for x in n.targets
            )
            and _taints(n.value, t)
            for n in nodes
        ) or any(
            last(c) in ("send_header", "add_header")
            and arg(c, 1)
            or _dotted(c.func).endswith(("headers.add", "headers.set"))
            and any(_taints(a, t) for a in c.args)
            for c in calls
        )
    if kind == "xss":
        sinks: list[ast.AST] = [
            n.value for n in nodes if isinstance(n, (ast.Return, ast.AugAssign)) and n.value
        ]
        sinks += [a for c in calls if last(c) in ("Markup", "write") for a in c.args]
        return any(_html_built(x, t) for e in sinks for x in ast.walk(e))
    if kind == "xxe":
        parsers = [c for c in calls if last(c) == "XMLParser"]
        explicit = any(
            k.arg == "resolve_entities"
            and isinstance(k.value, ast.Constant)
            and k.value.value is True
            for c in parsers
            for k in c.keywords
        )
        hardened = any(
            k.arg == "resolve_entities"
            and isinstance(k.value, ast.Constant)
            and k.value.value is False
            for c in parsers
            for k in c.keywords
        )
        parse = any(
            last(c) in ("fromstring", "parse", "XML", "parseString")
            and ("lxml" in _dotted(c.func) or _dotted(c.func).startswith(("etree.", "minidom.")))
            and arg(c)
            for c in calls
        )
        sax_ges = any(  # parser.setFeature(feature_external_ges, True): entities resolved
            last(c) == "setFeature"
            and len(c.args) == 2
            and _dotted(c.args[0]).endswith("feature_external_ges")
            and isinstance(c.args[1], ast.Constant)
            and bool(c.args[1].value)
            for c in calls
        )
        return (
            explicit or sax_ges or (parse and not hardened and "defusedxml" not in ast.dump(tree))
        )
    return False


def _is_header(c: ast.Call, name: str) -> bool:
    return bool(
        c.args and isinstance(c.args[0], ast.Constant) and str(c.args[0].value).lower() == name
    )


_SQL_SHAPE = re.compile(
    r"(?is)^\s*(?:select\b.{0,2000}?\bfrom\b|update\s+\S+\s+set\b"
    r"|insert\s+(?:or\s+\w+\s+)?into\s+\S+|delete\s+from\s+\S+)"
)


def _sql_text(e: ast.AST) -> str:
    """The string ``e`` builds, in source order, with `x` standing in for every runtime value."""
    if isinstance(e, ast.Constant) and isinstance(e.value, str):
        return e.value
    if isinstance(e, ast.JoinedStr):
        return "".join(_sql_text(v) if isinstance(v, ast.Constant) else " x " for v in e.values)
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
        return _sql_text(e.left) + _sql_text(e.right)
    if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Mod):
        return _sql_text(e.left)
    if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute) and e.func.attr == "format":
        return _sql_text(e.func.value)
    return " x "


def _is_sql(e: ast.AST) -> bool:
    """Does the string ``e`` builds read as SQL (real shape, not "Update failed: %s")?"""
    return bool(_SQL_SHAPE.match(_sql_text(e)))


def _sql_builds(nodes: list[ast.AST], names: frozenset[str]) -> list[list[ast.expr]]:
    """SQL strings assembled with f-strings, `+`, `%` or `.format` (python sql_concat).

    ``names`` are module-level constants bound to a SQL literal (`Q = "SELECT ..."`).
    """

    def has_sql(e: ast.AST) -> bool:
        return _is_sql(e) or any(isinstance(c, ast.Name) and c.id in names for c in ast.walk(e))

    out: list[list[ast.expr]] = []
    for n in nodes:
        if isinstance(n, (ast.JoinedStr, ast.BinOp)) and has_sql(n):
            out.append([n])
        elif (
            isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute)
            and n.func.attr == "format"
            and has_sql(n.func.value)
        ):
            out.append([*n.args, *(k.value for k in n.keywords)])
    return out


def _arg_names(f: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> frozenset[str]:
    a = f.args
    return frozenset(x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs))


Helper = tuple[list[str], dict[str, set[str]]]  # (positional params, sink kind -> params)


def _is_char_filter(f: ast.FunctionDef) -> bool:
    """Does ``f`` only return its input cut down to ``[A-Za-z0-9_-]``?

    `return "".join(c for c in s if c.isalnum() or c in "-_")`: the result holds no path,
    shell, SQL or markup metacharacter, so calling it cuts taint.
    """
    if f.decorator_list:
        return False
    stmts = f.body[1:] if ast.get_docstring(f) is not None else f.body
    match stmts:
        case [
            ast.Return(
                value=ast.Call(
                    func=ast.Attribute(value=ast.Constant(value=str(sep)), attr="join"),
                    args=[ast.GeneratorExp(elt=ast.Name(id=elt), generators=[gen])],
                )
            )
        ]:
            return (
                set(sep) <= set("-_")
                and isinstance(gen.target, ast.Name)
                and gen.target.id == elt
                and len(gen.ifs) == 1
                and _keeps_safe_chars(gen.ifs[0], elt)
            )
    return False


# attributes (or their names as strings) that open a namespace or a function for rewriting
_NAMESPACE_WORDS = frozenset(
    {"__dict__", "__setattr__", "__code__", "__globals__", "f_locals", "f_globals"}
)


def _rebinds_dynamically(node: ast.AST) -> bool:
    """Can ``node`` rebind a module name without spelling it anywhere?"""
    match node:
        case ast.Name(
            id="globals" | "locals" | "vars" | "exec" | "eval" | "builtins" | "__builtins__"
        ):
            return True
        case ast.Attribute(attr=word) | ast.Constant(value=str(word)) if word in _NAMESPACE_WORDS:
            return True
        case ast.Attribute(value=ast.Name(id="sys"), attr="modules"):
            return True
        case ast.alias(name="builtins") | ast.ImportFrom(module="builtins"):
            return True
        case ast.alias(name="*"):
            return True
        case ast.ImportFrom(module="sys", names=names):
            return any(a.name == "modules" for a in names)
        case ast.Call(func=ast.Name(id="setattr" | "delattr"), args=[target, *_]):
            # an object's own attributes are not module names; anything else might be a module
            return not (isinstance(target, ast.Name) and target.id in ("self", "cls"))
    return False


def _words(node: ast.AST) -> Iterator[str]:
    """Every word ``node`` itself spells: identifiers of any kind and string constants."""
    for _, value in ast.iter_fields(node):
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, bytes):
                item = item.decode("latin-1")
            if isinstance(item, str):
                yield from re.findall(r"\w+", item)


def char_filters(source: str) -> frozenset[str]:
    """Names of the module ``source`` that can only ever mean a character-filter sanitizer.

    An allowlist: a name is trusted only if the module spells it nowhere but in its one
    top-level `def` and in direct calls `name(...)`. Attribute access on it, passing it as a
    value, any binding, or the word in a string constant all count as an escape.

    Code can also rebind a name it never spells (`globals()[key] = f`, `exec(config)`,
    `setattr(module, key, f)`), which the allowlist cannot see, so a module doing that has no
    trusted filter. Known limit: a rebind made from another module is not seen.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return frozenset()
    defs = {f.name: f for f in tree.body if isinstance(f, ast.FunctionDef) and _is_char_filter(f)}
    if not defs:
        return frozenset()
    nodes = list(ast.walk(tree))
    allowed = {id(f) for f in defs.values()}
    allowed |= {
        id(n.func) for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    escaped: set[str] = set()
    for node in nodes:
        if _rebinds_dynamically(node):
            return frozenset()
        if (  # `s = setattr`: whatever `s` is later called on, we would not see it
            isinstance(node, ast.Name)
            and node.id in ("setattr", "delattr", "getattr")
            and id(node) not in allowed
        ):
            return frozenset()
        if id(node) not in allowed:
            escaped.update(_words(node))
    return frozenset(defs) - escaped


def _keeps_safe_chars(test: ast.expr, char: str) -> bool:
    """`c.isalnum()` / `c in "-_"`, or an `or` of those: nothing else gets through."""
    match test:
        case ast.BoolOp(op=ast.Or(), values=values):
            return all(_keeps_safe_chars(v, char) for v in values)
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id=n), attr="isalnum" | "isdigit" | "isalpha"),
            args=[],
        ):
            return n == char
        case ast.Compare(
            left=ast.Name(id=n), ops=[ast.In()], comparators=[ast.Constant(value=str(allowed))]
        ):
            return n == char and set(allowed) <= set("-_")
    return False


# calls that use a path or URL as it is: a filtered value passed straight in stays filtered
_AS_IS_SINKS = frozenset({"open", "send_file", "send_from_directory"})


def _unchanged_uses(tree: ast.AST, names: frozenset[str]) -> set[ast.AST]:
    """Calls to the sanitizers ``names`` whose value reaches a sink as it is.

    An allowlist of contexts: f-string field, `+`, `os.path.join`, a sink argument, or a
    plain variable whose every read is again one of these. Anything else (`.replace()`, a
    decoder, a subscript, `return`) can turn safe text back into an attack.
    """
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    reads: dict[str, list[ast.AST]] = {}
    shared: set[str] = set()  # `global` / `nonlocal`: read where we cannot see
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            reads.setdefault(node.id, []).append(node)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            shared.update(node.names)

    def kept(node: ast.AST, seen: set[str]) -> bool:
        match parents.get(node):
            case (
                ast.FormattedValue(conversion=-1, format_spec=None)
                | ast.JoinedStr()
                | ast.BinOp(op=ast.Add())
                | ast.keyword()
            ) as outer:
                return kept(outer, seen)
            case ast.Call(func=func) as call if node is not func:
                name = _dotted(func)
                if name == "os.path.join":
                    return kept(call, seen)
                return name.rsplit(".", 1)[-1] in _AS_IS_SINKS
            case (
                ast.Assign(targets=[ast.Name(id=var)])
                | ast.AnnAssign(target=ast.Name(id=var))
                | ast.AugAssign(target=ast.Name(id=var), op=ast.Add())
            ):
                if var in seen:
                    return True
                seen.add(var)
                return var not in shared and all(kept(r, seen) for r in reads.get(var, []))
        return False

    return {
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in names
        and kept(node, set())
    }


class _DropCalls(ast.NodeTransformer):
    """Replace the given sanitizer calls with a constant: their result carries no taint."""

    def __init__(self, calls: set[ast.AST]) -> None:
        self.calls = calls

    def visit_Call(self, node: ast.Call) -> ast.AST:
        """Swap a listed call for `""`, else recurse."""
        if node in self.calls:
            return ast.copy_location(ast.Constant(""), node)
        return self.generic_visit(node)


def wrapper_sinks(
    text: str, kinds: list[str], name: str = "", clean: frozenset[str] = frozenset()
) -> dict[str, Helper]:
    """Helpers in ``text`` whose own parameters flow into a request sink.

    Covers `def fetch(u): return urlopen(u)` and `FETCH = lambda u: urlopen(u)` (also inside a
    tuple assignment). A bare `lambda` text is the parsed module-level helper ``name``. Callers
    that pass request data in one of those parameters reach the sink themselves.
    ``clean`` names same-file sanitizers (``char_filters``) whose calls cut the flow where the
    value reaches a sink unchanged.
    """
    try:
        tree = ast.parse(textwrap.dedent(text))
        if clean:
            tree = _DropCalls(_unchanged_uses(tree, clean)).visit(tree)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    helpers: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda]] = []
    for st in tree.body:  # top level only: the function itself, never nested defs or methods
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            helpers.append((st.name, st))
        elif isinstance(st, ast.Expr) and isinstance(st.value, ast.Lambda) and name:
            helpers.append((name, st.value))
        elif isinstance(st, ast.Assign):
            for tgt in st.targets:
                pairs: list[tuple[ast.expr, ast.expr]] = [(tgt, st.value)]
                if isinstance(tgt, ast.Tuple) and isinstance(st.value, ast.Tuple):
                    pairs = list(zip(tgt.elts, st.value.elts, strict=False))
                helpers += [
                    (t.id, v)
                    for t, v in pairs
                    if isinstance(t, ast.Name) and isinstance(v, ast.Lambda)
                ]
    out: dict[str, Helper] = {}
    for hname, f in helpers:
        nodes = list(ast.walk(f))
        calls = [c for c in nodes if isinstance(c, ast.Call)]
        const = _const_names(nodes)
        reach: dict[str, set[str]] = {}
        for p in _arg_names(f) - _allow_checked(nodes):
            t = _tainted_names(nodes, frozenset({p}))
            for kind in kinds:
                if _request_verdict(kind, f, const, nodes, calls, t):
                    reach.setdefault(kind, set()).add(p)
        if reach:
            out[hname] = ([a.arg for a in (*f.args.posonlyargs, *f.args.args)], reach)
    return out


def _allow_checked(nodes: list[ast.AST]) -> set[str]:
    """Parameters a helper validates in a condition (`is_safe_url(u)`, `u in ALLOWED`)."""
    out: set[str] = set()
    for n in nodes:
        if not isinstance(n, (ast.If, ast.IfExp, ast.While, ast.Assert)):
            continue
        for x in ast.walk(n.test):
            call = isinstance(x, ast.Call) and _dotted(x.func).rsplit(".", 1)[-1] in _ALLOW_CHECKS
            member = isinstance(x, ast.Compare) and any(
                isinstance(o, (ast.In, ast.NotIn)) for o in x.ops
            )
            if call or member:
                out |= {y.id for y in ast.walk(x) if isinstance(y, ast.Name)}
    return out


def wrapper_calls(text: str, decorators: list[str], helpers: dict[str, Helper]) -> set[str]:
    """Sink kinds the function in ``text`` reaches by passing request data to ``helpers``."""
    try:
        tree = ast.parse(textwrap.dedent("\n".join([*decorators, text])))
    except (SyntaxError, ValueError, RecursionError):
        return set()
    nodes = list(ast.walk(tree))
    return _fed_kinds(nodes, _tainted_names(nodes), helpers)


def wrapper_helper(text: str, helpers: dict[str, Helper]) -> Helper | None:
    """``text`` as a helper one level up: its parameters that reach a sink through ``helpers``
    (`def a(u): return b(u)` with `b` a helper). None when no parameter does."""
    try:
        tree = ast.parse(textwrap.dedent(text))
    except (SyntaxError, ValueError, RecursionError):
        return None
    f = tree.body[0] if tree.body else None
    if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    nodes = list(ast.walk(f))
    base = _fed_kinds(nodes, _tainted_names(nodes), helpers)  # request data alone
    reach: dict[str, set[str]] = {}
    for p in _arg_names(f) - _allow_checked(nodes):
        for kind in _fed_kinds(nodes, _tainted_names(nodes, frozenset({p})), helpers) - base:
            reach.setdefault(kind, set()).add(p)
    return ([a.arg for a in (*f.args.posonlyargs, *f.args.args)], reach) if reach else None


def _fed_kinds(nodes: list[ast.AST], t: set[str], helpers: dict[str, Helper]) -> set[str]:
    """Sink kinds reached by passing names in ``t`` (or request data) to ``helpers``."""
    dicts = {  # d = {"u": ...}: lets `helper(**d)` feed only the keys that carry request data
        x.targets[0].id: x.value
        for x in nodes
        if isinstance(x, ast.Assign)
        and len(x.targets) == 1
        and isinstance(x.targets[0], ast.Name)
        and isinstance(x.value, ast.Dict)
    }

    def kw_fed(v: ast.expr, everything: set[str]) -> set[str]:
        d = dicts.get(v.id) if isinstance(v, ast.Name) else v
        if not isinstance(d, ast.Dict) or not all(
            isinstance(k, ast.Constant) and isinstance(k.value, str) for k in d.keys
        ):
            return everything if _taints(v, t) else set()  # unknown mapping: assume any param
        return {
            str(k.value)
            for k, val in zip(d.keys, d.values, strict=True)
            if isinstance(k, ast.Constant) and _taints(val, t)
        }

    out: set[str] = set()
    for c in nodes:
        # `fetch(x)`, not `obj.get(x)`: no receiver guessing
        if not (isinstance(c, ast.Call) and isinstance(c.func, ast.Name)):
            continue
        if c.func.id not in helpers:
            continue
        order, reach = helpers[c.func.id]
        fed: set[str] = set()
        for i, a in enumerate(c.args):
            if isinstance(a, ast.Starred):
                fed |= set(order[i:]) if _taints(a, t) else set()
            elif i < len(order) and _taints(a, t):
                fed.add(order[i])
        fed |= {k.arg for k in c.keywords if k.arg and _taints(k.value, t)}
        everything = {p for ps in reach.values() for p in ps}
        for k in c.keywords:
            if k.arg is None:  # **kwargs
                fed |= kw_fed(k.value, everything)
        out |= {kind for kind, ps in reach.items() if ps & fed}
    return out


def _template_writes(nodes: list[ast.AST], calls: list[ast.Call]) -> list[list[ast.expr]]:
    """`f.write(t)` where ``t`` (or the value it was assigned) is Jinja source built from
    values: stored template injection once the file is rendered."""
    assigned = {
        n.targets[0].id: n.value
        for n in nodes
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
    }
    out: list[list[ast.expr]] = []
    for c in calls:
        if not (isinstance(c.func, ast.Attribute) and c.func.attr in ("write", "write_text")):
            continue
        if not c.args:
            continue
        e = c.args[0]
        e = assigned.get(e.id, e) if isinstance(e, ast.Name) else e
        if any(
            isinstance(x, ast.Constant) and isinstance(x.value, str) and _JINJA_RX.search(x.value)
            for x in ast.walk(e)
        ):
            out.append([e])
    return out


def _python_taint(
    text: str, kinds: list[str], decorators: list[str], sql_names: frozenset[str] = frozenset()
) -> dict[str, str]:
    try:
        tree = ast.parse(textwrap.dedent("\n".join([*decorators, text])))
    except (SyntaxError, ValueError, RecursionError):
        return {k: "tainted" for k in kinds}  # unparsable: assume the worst
    nodes = list(ast.walk(tree))  # one walk shared by every analysis below
    const = _const_names(nodes)
    calls = [n for n in nodes if isinstance(n, ast.Call)]
    tainted = _tainted_names(nodes) if any(k in REQUEST_SINKS for k in kinds) else set()
    out: dict[str, str] = {}
    for kind in kinds:
        if kind in REQUEST_SINKS:
            verdict = _request_verdict(kind, tree, const, nodes, calls, tainted)
            out[kind] = "tainted" if verdict else "safe"
            continue
        if kind == "sql_concat":
            hits = _sql_builds(nodes, sql_names)
        elif kind == "template_write":
            hits = _template_writes(nodes, calls)
        else:
            hits = [a for c in calls if (a := _sink_args(kind, c)) is not None]
        constant = bool(hits) and all(_is_const(e, const) for a in hits for e in a)
        if kind in _AST_CONFIRMED and (not hits or constant and kind == "template_write"):
            out[kind] = "safe"  # pre-filter hit only, or a fixed template: nothing to report
            continue
        out[kind] = "constant" if constant else "tainted"
    return out


_STR_RX = re.compile(r"""\"(?:\\.|[^"\\\n])*\"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`""")
_INTERP_RX = re.compile(r"\$\{([^}]*)\}")
_IGNORE = frozenset(
    {"new", "true", "false", "null", "nil", "None", "String", "string", "str", "vec", "as", "mut"}
)


def _region(text: str, m: re.Match[str], kind: str) -> str:
    """Source text of the sink's arguments (balanced parens, or rest of statement)."""
    if kind == "sql_concat":
        return text[m.start() : text.find("\n", m.end()) if "\n" in text[m.end() :] else None]
    if text[m.end() - 1 : m.end()] == "=":  # `el.innerHTML = value`: the rest of the statement
        out: list[str] = []  # a blank rest or a trailing operator continues on the next line
        for line in text[m.end() :][:400].split("\n"):
            out.append(line.split(";", 1)[0])
            if ";" in line or (line.strip() and not re.search(r"[=+?:(,|&]\s*$", line)):
                break
        return "\n".join(out)
    if kind == "js_child_process":  # regex already consumed `(` and the first arg char
        start, depth = m.end() - 1, 1
    else:
        p = text.find("(", m.end() - 1 if text[m.end() - 1 : m.end()] == "(" else m.end())
        if p < 0 or (kind != "path_traversal" and p - m.end() > 3):
            return text[m.end() :][:200]  # shape unknown: let the identifier scan decide
        start, depth = p + 1, 1
        if kind == "path_traversal":
            start = text.find("(", m.start()) + 1
    end = start
    while end < len(text) and depth and end - start < 400:
        depth += (text[end] == "(") - (text[end] == ")")
        end += 1
    tail = ""
    if kind == "rust_command":  # chained `.arg(x)` calls on the same statement
        semi = text.find(";", end)
        tail = text[end : semi if semi >= 0 else end + 200]
    return text[start:end] + tail


_JS_SRC = re.compile(
    r"\breq(?:uest)?\.(?:query|body|params|cookies|signedCookies|headers|files|url|originalUrl)\b"
    # Koa: ctx.query / ctx.params / ctx.request.body / ctx.cookies.get(...)
    r"|\bctx\.(?:query|querystring|params|headers|cookies|url|href|request\.(?:body|query|files))\b"
)
# Browser-side attacker input (DOM XSS): the URL, referrer and window.name
_DOM_SRC = re.compile(
    r"\blocation\.(?:search|hash|href|pathname)\b|\bdocument\.(?:URL|documentURI|referrer|baseURI)\b"
    r"|\bwindow\.name\b"
)
_ASSIGN_RX = re.compile(
    r"(?:\b(?:var|let|const)\s+)?(\{[^}=]*\}|(?<![\w$])[\w$]+)\s*=(?![=>])\s*([^;\n]*)"
)
_IDENT_RX = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")


def _js_sees(raw: str, tainted: set[str] | frozenset[str], src: re.Pattern[str] = _JS_SRC) -> bool:
    """Does ``raw`` (string literals ignored) read a source (``src``) or a derived name?"""
    code = _STR_RX.sub('""', raw) + " " + " ".join(_INTERP_RX.findall(raw))
    return bool(src.search(code)) or any(i in tainted for i in _IDENT_RX.findall(code))


@functools.lru_cache(maxsize=8)
def _js_tainted(text: str, src: re.Pattern[str] = _JS_SRC) -> frozenset[str]:
    """Names assigned (transitively) from ``src`` data; computed once per function text."""
    tainted: set[str] = set()
    assigns = [(re.findall(r"[\w$]+", a), r) for a, r in _ASSIGN_RX.findall(text)]
    for _ in range(4):  # shortcut: bounded propagation depth, enough for handler-sized code
        for names, rhs in assigns:
            if _js_sees(rhs, tainted, src):
                tainted.update(names)
    return frozenset(tainted)


def _js_request_verdict(kind: str, text: str, region: str) -> bool:
    """JS/TS request-flow sink: tainted when the call arguments derive from `req.*`."""
    if kind == "dom_xss":
        # `cond ? a : b`: a source only in the condition picks a branch, it isn't written
        region = re.split(r"\?(?![.?])", _JS_HTML_SANITIZER.sub("0", region), maxsplit=1)[-1]
        return _js_sees(region, _js_tainted(text, _DOM_SRC), _DOM_SRC)
    tainted = _js_tainted(text)
    if kind == "xxe":
        return bool(re.search(r"\bnoent\s*:\s*true", region))
    if kind == "xss":
        if not _HTML_RX.search(region):
            return False
        region = _JS_HTML_SANITIZER.sub("0", region)  # escaped / numeric values are safe
    if kind == "nosql_injection" and re.match(r"\s*:\s*`[^`]*\$\{", region):  # after `$where`
        return True  # Mongo runs $where as JavaScript: any interpolation is code injection
    if kind == "nosql_injection" and (re.search(r"(?<!\$)\bwhere\s*:|=>|\bfunction\b", region)):
        return False  # Sequelize `{where: ...}` is parameterized SQL; Array.find takes a callback
    return _js_sees(region, tainted)


def _has_data(raw: str) -> bool:
    """Does a sink region contain any identifier once string literals are blanked?"""
    # Template interpolations are code: keep them before blanking string literals.
    region = _STR_RX.sub('""', raw) + " " + " ".join(_INTERP_RX.findall(raw))
    # identifiers after `.` (method chains, fields) are not data roots; bare ones are
    idents = re.findall(r"(?<![\w$.])[A-Za-z_$][\w$]*", region)
    return any(t not in _IGNORE for t in idents)


# A JS literal without interpolation, `+`-joined; used to prove an HTML-sink write is constant.
_JS_LIT = r"""(?:"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|\$(?!\{)|[^`\\$])*`)"""
_JS_CONCAT = rf"{_JS_LIT}(?:\s*\+\s*{_JS_LIT})*"
# after `innerHTML =`: the statement must end there (a next line may not continue it)
_CONST_ASSIGN = re.compile(
    rf"\s*{_JS_CONCAT}[ \t\r]*(?:[;}}]|\Z|\n(?!\s*(?:[-+*/%<>=?.,(\[|&^`]|in(?:stanceof)?\b)))"
)
_CONST_ARGS = re.compile(rf"\s*{_JS_CONCAT}(?:\s*,\s*{_JS_CONCAT})*\s*,?\s*\)")


# Every HTML-writing name the family knows, detected or not. Any mention that is not a proven
# literal write (`||=`, `['innerHTML']`, `Object.assign`, `$(el).html(x)`) keeps the finding.
_HTML_NAMES = re.compile(
    rf"\b(?:{_HTML_PROPS}|{_HTML_CALLS}|{_HTML_JSX}|srcdoc|setHTMLUnsafe|createContextualFragment)\b"
    # jQuery parses HTML in all of these, and `$(x)` itself does: literal arguments stay proven
    r"|\.\s*(?:html|append|prepend|after|before|replaceWith|wrap\w*)\b(?=\s*\()"
    r"|(?<![\w$])(?:\$|jQuery)(?=\s*\()"
    r"|\b(?:parseFromString|parseHTMLUnsafe)\b|\bdocument\s*(?=\[)"
)
_ASSIGN_OP = re.compile(r"\s*(?:\+|\|\||&&|\?\?)?=(?!=)")
_CALL_OPEN = re.compile(r"\s*\(")


def constant_html_writes(code: str, text: str) -> bool:
    """Is every HTML sink written with fixed literals only?

    ``code`` has comments and strings blanked, ``text`` only comments. A `\\u` escape left in
    ``code`` can spell any sink (`el.inner\\u0048TML`), so it proves nothing.
    """
    if "\\u" in code:
        return False
    sites = list(_HTML_NAMES.finditer(text))
    for site in sites:
        if op := _ASSIGN_OP.match(text, site.end()):
            proven = _CONST_ASSIGN.match(text, op.end())
        elif paren := _CALL_OPEN.match(text, site.end()):
            proven = _CONST_ARGS.match(text, paren.end())
        else:
            proven = None
        if not proven:
            return False
    return bool(sites)  # no write recognised: nothing proven


def _token_taint(matches: dict[str, tuple[str, re.Match[str]]]) -> dict[str, str]:
    """Non-Python heuristic: literal-only arguments are constant, any identifier is tainted."""
    out: dict[str, str] = {}
    for kind, (text, m) in matches.items():
        # every call site counts, not just the first regex hit
        regions = [_region(text, mm, kind) for mm in m.re.finditer(text)] or [
            _region(text, m, kind)
        ]
        if kind in REQUEST_SINKS:
            hot = any(_js_request_verdict(kind, text, r) for r in regions)
            out[kind] = "tainted" if hot else "safe"
            continue
        out[kind] = "tainted" if any(_has_data(r) for r in regions) else "constant"
    return out


def analyze(
    language: str,
    text: str,
    kinds: list[str],
    matches: dict[str, tuple[str, re.Match[str]]],
    decorators: list[str] | None = None,
    sql_consts: list[str] | None = None,
) -> dict[str, str]:
    """Map each matched sink signal to "tainted" or "constant"."""
    if language == "python":
        return _python_taint(text, kinds, decorators or [], frozenset(sql_consts or ()))
    return _token_taint({k: matches[k] for k in kinds if k in matches}) | {
        k: "tainted" for k in kinds if k not in matches
    }
