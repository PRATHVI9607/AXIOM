"""Intra-function taint: is a security sink's argument attacker-influenced? (unknown => tainted)."""

from __future__ import annotations

import ast
import functools
import re
import textwrap

from axiom.services.sink_models import (
    JS_DOM_REDIRECT_SOURCE,
    JS_PARAM_SOURCE,
    JS_SOURCE,
    PY_CLIENT_CLASSES,
    PY_CLIENT_METHODS,
    PY_CLIENT_NAMES,
    PY_CONNECTIONS,
    PY_FILE_SENDERS,
    PY_REDIRECTS,
    PY_SELF_SOURCES,
)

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
    "js_deserialize", "shell_c", "template_write", "path_prefix_check", "archive_slip",
    "expr_eval",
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
_AST_CONFIRMED = frozenset(
    {"shell_c", "template_write", "path_prefix_check", "archive_slip", "expr_eval"}
)
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_JINJA_RX = re.compile(r"\{%-?\s*(?:extends|block|include|if|for|set|macro|import)\b")
CONSTANT_FACTOR = 0.35  # constant-only sinks become a below-gate "hygiene" finding
UNPINNED_FACTOR = 0.7  # unsafe only on some library versions: one band down, still reported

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
    if isinstance(e, ast.Attribute):
        dotted = _dotted(e).removeprefix("self.")
        if dotted in _SAFE_ATTRS or dotted in {f"request.user.{a}" for a in _USER_SAFE}:
            return False
        if _dotted(e) in PY_SELF_SOURCES:
            return True
    return any(_taints(c, tainted, html) for c in ast.iter_child_nodes(e))


def _injected(args: ast.arguments) -> set[str]:
    """Parameters the framework fills itself (`db = Depends(..)`, `Annotated[X, Depends(..)]`)."""
    positional = (*args.posonlyargs, *args.args)
    pairs = list(
        zip(positional[len(positional) - len(args.defaults) :], args.defaults, strict=True)
    )
    pairs += [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults, strict=True) if d]
    pairs += [(a, a.annotation) for a in (*positional, *args.kwonlyargs) if a.annotation]
    return {
        a.arg
        for a, value in pairs
        if any(
            isinstance(x, ast.Call)
            and _dotted(x.func).rsplit(".", 1)[-1] in ("Depends", "Security")
            for x in ast.walk(value)
        )
    }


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
            tainted |= {a.arg for a in params} - typed - _injected(f.args)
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


def _internal_url(c: ast.Call, nodes: list[ast.AST], tainted: set[str]) -> bool:
    """`redirect(url_for("view"))`, or a target whose scheme and host the code itself writes."""
    a = c.args[0] if c.args else next((k.value for k in c.keywords if k.arg == "url"), None)
    if isinstance(a, ast.Name):  # one local assignment: `url = f"{settings.front}/#{token}"`
        bound = [
            n.value
            for n in nodes
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == a.id for t in n.targets)
        ]
        a = bound[0] if len(bound) == 1 else a
    if (
        isinstance(a, ast.Call)
        and isinstance(a.func, ast.Name)
        and a.func.id in ("url_for", "reverse")
        and bool(a.args)
        and isinstance(a.args[0], ast.Constant)
    ):
        return True
    if isinstance(a, ast.JoinedStr):
        parts: list[ast.expr] = list(a.values)
    elif isinstance(a, ast.BinOp) and isinstance(a.op, ast.Add):
        parts = [a.right]
        while isinstance(a.left, ast.BinOp) and isinstance(a.left.op, ast.Add):
            a = a.left
            parts.insert(0, a.right)
        parts.insert(0, a.left)
    else:
        return False
    head = parts[0]
    if isinstance(head, ast.Constant):
        return bool(_FIXED_URL.match(f'"{head.value}'))
    base = head.value if isinstance(head, ast.FormattedValue) else head
    rest = parts[1] if len(parts) > 1 else None  # must not extend the host (`{base}{path}`)
    return not _taints(base, tainted) and (
        rest is None
        or isinstance(rest, ast.Constant)
        and str(rest.value).startswith(("/", "?", "#"))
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
            or (last(c) in PY_FILE_SENDERS and arg(c, 0, "path"))
            # werkzeug safe_joins the filename: risky when the directory is user-chosen, or is
            # the app root (the filename then reaches source, .env, the DB)
            or (last(c) == "send_from_directory" and arg(c, 0, "directory"))
            or (last(c) == "send_from_directory" and _app_root(c.args[:1]) and arg(c, 1, "path"))
            for c in calls
        )
    if kind == "ssrf":

        def client_call(c: ast.Call) -> bool:
            """`session.get(url)` where the function builds an HTTP client."""
            owner = _dotted(c.func).split(".")[-2:-1]
            if last(c) not in PY_CLIENT_METHODS or not owner or owner[0] not in PY_CLIENT_NAMES:
                return False
            return any(_dotted(n).endswith(PY_CLIENT_CLASSES) for n in nodes)

        return any(
            ((_dotted(c.func).startswith(_REQ_CALLS) or last(c) == "urlopen") and arg(c, 0, "url"))
            or (last(c) in PY_CONNECTIONS and arg(c, 0, "host"))
            or (arg(c, 0, "url") and client_call(c))
            for c in calls
        )
    if kind == "open_redirect":
        return any(
            (last(c) in PY_REDIRECTS and arg(c, 0, "url") and not _internal_url(c, nodes, t))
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
        if any(_html_built(x, t) for e in sinks for x in ast.walk(e)):
            return True
        # a template tag's output and `mark_safe(..)` skip auto-escaping: parameters count too
        trusted: list[ast.AST] = [
            a for c in calls if last(c) in ("mark_safe", "SafeString") for a in c.args
        ]
        if any(
            _dotted(d.func if isinstance(d, ast.Call) else d).startswith("register.")
            for n in nodes
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            for d in n.decorator_list
        ):
            trusted += sinks
        if not any(_is_html(x) for e in trusted for x in ast.walk(e)):
            return False
        seeded = _tainted_names(nodes, frozenset(_params(nodes)))
        return any(_html_built(x, seeded) for e in trusted for x in ast.walk(e))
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


def _positional(f: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> list[str]:
    """Parameter names a call site's positional arguments bind to (a method's self is bound)."""
    names = [a.arg for a in (*f.args.posonlyargs, *f.args.args)]
    return names[1:] if names[:1] in (["self"], ["cls"]) else names


def wrapper_sinks(text: str, kinds: list[str], name: str = "") -> dict[str, Helper]:
    """Helpers in ``text`` whose own parameters flow into a request sink.

    Covers `def fetch(u): return urlopen(u)` and `FETCH = lambda u: urlopen(u)` (also inside a
    tuple assignment). A bare `lambda` text is the parsed module-level helper ``name``. Callers
    that pass request data in one of those parameters reach the sink themselves.
    """
    try:
        tree = ast.parse(textwrap.dedent(text))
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
        for p in _arg_names(f) - _allow_checked(nodes) - {"self", "cls"}:
            t = _tainted_names(nodes, frozenset({p}))
            for kind in kinds:
                if _request_verdict(kind, f, const, nodes, calls, t):
                    reach.setdefault(kind, set()).add(p)
        if reach:
            out[hname] = (_positional(f), reach)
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
    return (_positional(f), reach) if reach else None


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
        # `fetch(x)` or a method on itself (`self.fetch(x)`), not `obj.get(x)`: no guessing
        if not isinstance(c, ast.Call):
            continue
        f = c.func
        if isinstance(f, ast.Name):
            name = f.id
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            name = f"{f.value.id}.{f.attr}"
        else:
            continue
        if name not in helpers:
            continue
        order, reach = helpers[name]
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


def _resolved(e: ast.AST, imports: dict[str, str]) -> str:
    """``e`` as a dotted name with its first part read through the file's imports."""
    head, dot, rest = _dotted(e).partition(".")
    return imports.get(head, head) + dot + rest


def _bindings(nodes: list[ast.AST]) -> dict[str, list[ast.expr]]:
    out: dict[str, list[ast.expr]] = {}
    for n in nodes:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    out.setdefault(t.id, []).append(n.value)
    return out


_PATH_NAMED = re.compile(r"(?i)file|path|dir|dest|dst|target|full|real|abs|root")
_URL_NAMED = re.compile(r"(?i)url|uri|route|href|path_info")
_DIR_NAMED = re.compile(r"(?i)dir|root|base|folder|cwd")
_PATH_BUILDERS = ("realpath", "abspath", "normpath", "resolve", "joinpath")


def _path_like(e: ast.AST, bound: dict[str, list[ast.expr]], seen: frozenset[str]) -> bool:
    """Is ``e`` a file system path: built by path code, or named like one?"""
    if isinstance(e, ast.Call):
        last = _dotted(e.func).rsplit(".", 1)[-1] or getattr(e.func, "attr", "")
        if last in _PATH_BUILDERS:
            return True
        return last in ("str", "fspath") and bool(e.args) and _path_like(e.args[0], bound, seen)
    if isinstance(e, ast.BinOp):
        return isinstance(e.op, ast.Div)
    name = _dotted(e).rsplit(".", 1)[-1]
    if not name or _URL_NAMED.search(name):
        return False
    if _PATH_NAMED.search(name):
        return True
    return name not in seen and any(
        _path_like(v, bound, seen | {name}) for v in bound.get(name, ())
    )


def _sep_ended(e: ast.AST, bound: dict[str, list[ast.expr]], seen: frozenset[str]) -> bool:
    """Does the string ``e`` end with a path separator, so a sibling can't share the prefix?"""
    if isinstance(e, ast.Constant):
        return isinstance(e.value, str) and e.value.endswith(("/", "\\"))
    if isinstance(e, ast.JoinedStr):
        return bool(e.values) and _sep_ended(e.values[-1], bound, seen)
    if isinstance(e, ast.FormattedValue):
        return _sep_ended(e.value, bound, seen)
    if isinstance(e, ast.BinOp):
        return isinstance(e.op, ast.Add) and _sep_ended(e.right, bound, seen)
    if _dotted(e).rsplit(".", 1)[-1] == "sep":
        return True
    if isinstance(e, ast.Call):  # os.path.join(root, "")
        last = e.args[-1] if e.args else None
        return isinstance(last, ast.Constant) and last.value == ""
    if isinstance(e, ast.Name) and e.id not in seen:
        values = bound.get(e.id, [])
        return bool(values) and all(_sep_ended(v, bound, seen | {e.id}) for v in values)
    return False


def _prefix_checks(
    nodes: list[ast.AST], calls: list[ast.Call], const: set[str], imports: dict[str, str]
) -> list[list[ast.expr]]:
    """`path.startswith(base)` / `os.path.commonprefix(..)` containment on a bare prefix."""
    bound = _bindings(nodes)
    out: list[list[ast.expr]] = []
    for c in calls:
        if _resolved(c.func, imports) == "os.path.commonprefix":
            if c.args and not _is_const(c.args[0], const):
                out.append([c.args[0]])
        elif isinstance(c.func, ast.Attribute) and c.func.attr == "startswith" and len(c.args) == 1:
            prefix = c.args[0]
            named = prefix.args[0] if isinstance(prefix, ast.Call) and prefix.args else prefix
            if (
                _DIR_NAMED.search(_dotted(named).rsplit(".", 1)[-1])
                and not _is_const(prefix, const)
                and not _sep_ended(prefix, bound, frozenset())
                and _path_like(c.func.value, bound, frozenset())
            ):
                out.append([prefix])
    return out


_ARCHIVE_OWNERS = frozenset({"member", "info", "zipinfo", "tarinfo"})
_CHECK_NAMED = re.compile(r"(?i)within|contain|inside|is_safe|safe_path|check_path")
_UPLOAD_OWNERS = frozenset({"file", "upload", "f"})
_NAME_ONLY = frozenset({"basename", "secure_filename", "extname"})
_CONTAINMENT = frozenset(
    {"is_relative_to", "relative_to", "commonpath", "commonprefix", "startswith"}
)


def _entry_name(e: ast.AST) -> bool:
    """Does ``e`` carry an archive or upload entry name that was not cut to a bare file name?"""
    if isinstance(e, ast.Call) and _dotted(e.func).rsplit(".", 1)[-1] in _NAME_ONLY:
        return False
    if isinstance(e, ast.Attribute):
        owner = _dotted(e.value).rsplit(".", 1)[-1]
        if (
            e.attr == "linkname"
            or e.attr in ("name", "filename")
            and owner in _ARCHIVE_OWNERS
            or e.attr == "filename"
            and owner in _UPLOAD_OWNERS | {"zipinfo"}
        ):
            return True
    return any(_entry_name(c) for c in ast.iter_child_nodes(e))


def _archive_joins(
    nodes: list[ast.AST], calls: list[ast.Call], imports: dict[str, str]
) -> list[list[ast.expr]]:
    """`os.path.join(dest, member.name)` whose result is never checked to stay inside."""
    out: list[list[ast.expr]] = []
    for c in calls:
        if _resolved(c.func, imports) != "os.path.join" or not any(map(_entry_name, c.args[1:])):
            continue
        if _entry_name(c.args[0]):  # a path inside the archive, not a destination on disk
            continue
        holders: set[str] = set()
        for n in sorted((n for n in nodes if isinstance(n, ast.Assign)), key=lambda n: n.lineno):
            if any(
                x is c or isinstance(x, ast.Name) and x.id in holders for x in ast.walk(n.value)
            ):
                holders |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        contained = any(
            _CHECK_NAMED.search(_dotted(k.func).rsplit(".", 1)[-1])
            or getattr(k.func, "attr", "") in _CONTAINMENT
            for k in calls
            if any(x is c or isinstance(x, ast.Name) and x.id in holders for x in ast.walk(k))
        )
        if not contained:
            out.append(list(c.args[1:]))
    return out


def _expr_evals(calls: list[ast.Call], imports: dict[str, str]) -> list[list[ast.expr]]:
    """`sympify(x)` / `parse_expr(x)`: sympy evaluates the string as Python."""
    out: list[list[ast.expr]] = []
    for c in calls:
        name = _resolved(c.func, imports)
        if name.rsplit(".", 1)[-1] in ("sympify", "parse_expr") and (
            "." not in name or name.startswith("sympy.")
        ):
            out.append(c.args[:1])
    return out


def _unpinned_lxml(calls: list[ast.Call], const: set[str], imports: dict[str, str]) -> bool:
    """An lxml parser that leaves `resolve_entities` to the library: lxml < 5 then reads
    external entities. A parse of fixed input only is not reported."""
    built = any(
        _resolved(c.func, imports) in ("lxml.etree.XMLParser", "etree.XMLParser")
        and not any(k.arg == "resolve_entities" for k in c.keywords)
        for c in calls
    )
    inputs = [
        c.args[0]
        for c in calls
        if c.args and _dotted(c.func).rsplit(".", 1)[-1] in ("parse", "fromstring", "XML")
    ]
    return built and not (inputs and all(_is_const(a, const) for a in inputs))


def _python_taint(
    text: str,
    kinds: list[str],
    decorators: list[str],
    sql_names: frozenset[str] = frozenset(),
    imports: dict[str, str] | None = None,
) -> dict[str, str]:
    imports = imports or {}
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
            if kind == "xxe" and not verdict and _unpinned_lxml(calls, const, imports):
                out[kind] = "unpinned"
            continue
        if kind == "path_prefix_check":
            hits = _prefix_checks(nodes, calls, const, imports)
        elif kind == "archive_slip":
            hits = _archive_joins(nodes, calls, imports)
        elif kind == "expr_eval":
            hits = _expr_evals(calls, imports)
        elif kind == "sql_concat":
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
    if kind == "ssrf":  # the URL (or options) argument: request data in a body is not SSRF
        return _split_args(text, start)[0]
    tail = ""
    if kind == "rust_command":  # chained `.arg(x)` calls on the same statement
        semi = text.find(";", end)
        tail = text[end : semi if semi >= 0 else end + 200]
    return text[start:end] + tail


_JS_SRC = re.compile(JS_SOURCE)
# Browser-side attacker input (DOM XSS): the URL, referrer and window.name
_DOM_SRC = re.compile(
    r"\blocation\.(?:search|hash|href|pathname)\b|\bdocument\.(?:URL|documentURI|referrer|baseURI)\b"
    r"|\bwindow\.name\b"
)
_ASSIGN_RX = re.compile(
    r"(?:\b(?:var|let|const)\s+)?(\{[^}=]*\}|(?<![\w$])[\w$]+)"
    r"(?:\s*(?<=[\w$}]):\s*[A-Z\w$.]+(?:<[^=;\n]*>)?(?:\[\])?(?=\s*=))?"  # TS annotation
    r"\s*=(?![=>])\s*([^;\n]*)"
)
_IDENT_RX = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")


@functools.lru_cache(maxsize=4096)  # helper analysis asks about the same arguments repeatedly
def _js_code(raw: str) -> tuple[str, frozenset[str]]:
    """``raw`` with string literals dropped (interpolations kept), and the names it reads."""
    code = _STR_RX.sub('""', raw) + " " + " ".join(_INTERP_RX.findall(raw))
    return code, frozenset(_IDENT_RX.findall(code))


def _js_sees(raw: str, tainted: set[str] | frozenset[str], src: re.Pattern[str] = _JS_SRC) -> bool:
    """Does ``raw`` (string literals ignored) read a source (``src``) or a derived name?"""
    code, names = _js_code(raw)
    return not names.isdisjoint(tainted) or bool(src.search(code))


_NEVER = re.compile(r"(?!)")  # no source: only the seeded names count

_OPEN, _CLOSE = "([{", ")]}"


@functools.lru_cache(maxsize=16)  # read-only: a caller is asked for its bindings twice
def _assignments(text: str) -> list[tuple[list[str], str]]:
    """(bound names, right-hand side) pairs; an unclosed bracket runs on to its close."""
    out = []
    for m in _ASSIGN_RX.finditer(text):
        rhs = m[2]
        depth = sum(rhs.count(c) for c in _OPEN) - sum(rhs.count(c) for c in _CLOSE)
        end = m.end(2)
        while depth > 0 and end < len(text) and end - m.start(2) < 1000:
            depth += (text[end] in _OPEN) - (text[end] in _CLOSE)
            end += 1
        out.append((re.findall(r"[\w$]+", m[1]), text[m.start(2) : end]))
    return out


def _propagate(
    assigns: list[tuple[list[str], str]], tainted: set[str], src: re.Pattern[str]
) -> None:
    for _ in range(4):  # shortcut: bounded propagation depth, enough for handler-sized code
        for names, rhs in assigns:
            if _js_sees(rhs, tainted, src):
                tainted.update(names)


def _derived(assigns: list[tuple[list[str], str]], names: list[str]) -> frozenset[str]:
    """``names`` and everything assigned (transitively) from them."""
    tainted = set(names)
    reads = [(bound, _js_code(rhs)[1]) for bound, rhs in assigns]
    for _ in range(4):  # same depth as `_propagate`
        for bound, used in reads:
            if not used.isdisjoint(tainted):
                tainted.update(bound)
    return frozenset(tainted)


@functools.lru_cache(maxsize=8)
def _js_tainted(text: str, src: re.Pattern[str] = _JS_SRC) -> frozenset[str]:
    """Names assigned (transitively) from ``src`` data; computed once per function text."""
    tainted: set[str] = set(JS_PARAM_SOURCE.findall(text)) if src is _JS_SRC else set()
    _propagate(_assignments(text), tainted, src)
    return frozenset(tainted)


_STATUS_ARG = re.compile(r"^\s*(?:30\d\s*,\s*)?(?:\{\s*[\"']?[Ll]ocation[\"']?\s*:\s*)?")
# `/path..` (never `//host` or `/\\host`), a complete `https://host/`, or the page's own origin
_FIXED_URL = re.compile(
    r"(?:[\"'`]/[^/\\\"'`$]|[\"'`]https?://[\w.-]+(?::\d+)?[/?#]|[\"'`][?#]"
    r"|(?:window\.)?location\.origin\s*\+)"
)


def _js_internal_url(text: str, region: str) -> bool:
    """Does the redirect target start with a fixed path or origin written in the code?"""
    target = region[_STATUS_ARG.match(region).end() :].lstrip()  # type: ignore[union-attr]
    if name := re.match(r"([A-Za-z_$][\w$]*)\s*(?:[)};,\n]|$)", target):
        bound = [rhs for names, rhs in _assignments(text) if names == [name[1]]]
        if len(bound) == 1:
            target = bound[0].lstrip()
    return bool(_FIXED_URL.match(target))


def _js_request_verdict(
    kind: str, text: str, region: str, seeded: frozenset[str] | None = None
) -> bool:
    """JS/TS request-flow sink: tainted when the call arguments derive from `req.*`, or, with
    ``seeded``, from those names (a helper's parameter and what is assigned from it)."""

    def sees(raw: str, src: re.Pattern[str] = _JS_SRC) -> bool:
        if seeded is not None:
            return _js_sees(raw, seeded, _NEVER)
        return _js_sees(raw, _js_tainted(text, src), src)

    if kind == "dom_xss":
        # `cond ? a : b`: a source only in the condition picks a branch, it isn't written
        region = re.split(r"\?(?![.?])", _JS_HTML_SANITIZER.sub("0", region), maxsplit=1)[-1]
        return sees(region, _DOM_SRC)
    if kind == "open_redirect":
        if _js_internal_url(text, region):
            return False
        if sees(region, JS_DOM_REDIRECT_SOURCE):
            return True
    if kind == "xxe":
        return bool(re.search(r"\bnoent\s*:\s*true", region)) and (seeded is None or sees(region))
    if kind == "xss":
        if not _HTML_RX.search(region):
            return False
        region = _JS_HTML_SANITIZER.sub("0", region)  # escaped / numeric values are safe
    if kind == "nosql_injection" and re.match(r"\s*:\s*`[^`]*\$\{", region):  # after `$where`
        return True  # Mongo runs $where as JavaScript: any interpolation is code injection
    if kind == "nosql_injection" and (re.search(r"(?<!\$)\bwhere\s*:|=>|\bfunction\b", region)):
        return False  # Sequelize `{where: ...}` is parameterized SQL; Array.find takes a callback
    return sees(region)


def _split_args(text: str, start: int) -> list[str]:
    """Top-level comma parts of the bracketed list opening just before ``start``."""
    parts, depth, last, quote = [], 1, start, ""
    i = start
    while i < len(text) and i - start < 2000:
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in "\"'`":
            quote = ch
        elif ch in "([{<":
            depth += ch != "<"
        elif ch in ")]}":
            depth -= 1
            if not depth:
                break
        elif ch == "," and depth == 1:
            parts.append(text[last:i])
            last = i + 1
        i += 1
    parts.append(text[last:i])
    return parts


_DECORATOR_RX = re.compile(r"@[\w.]+(?:\s*\((?:[^()]|\([^()]*\))*\))?")
_MODIFIER_RX = re.compile(r"^(?:(?:public|private|protected|readonly)\s+)+")


def _js_params(text: str) -> list[list[str]]:
    """Names bound by each positional parameter of the function ``text``."""
    text = _DECORATOR_RX.sub("", text)
    head = re.match(r"[^(=]*?(?<![\w$])([A-Za-z_$][\w$]*)\s*=>", text)  # `x => ..`
    if head:
        return [[head[1]]]
    p = text.find("(")
    if p < 0:
        return []
    out: list[list[str]] = []
    for part in _split_args(text, p + 1):
        part = _MODIFIER_RX.sub("", part.strip()).removeprefix("...")
        if part[:1] in ("{", "["):
            out.append(re.findall(r"[A-Za-z_$][\w$]*", part.split("}")[0].split("]")[0]))
        else:
            out.append(re.findall(r"^[A-Za-z_$][\w$]*", part))
    return out


JsHelper = dict[str, set[int]]  # sink kind -> parameter positions that reach it


def js_wrapper_sinks(text: str, hits: dict[str, tuple[str, re.Match[str]]]) -> JsHelper:
    """Which parameters of the JS/TS function ``text`` flow into its request sinks ``hits``."""
    out: JsHelper = {}
    params = _js_params(text)
    derived: dict[str, list[frozenset[str]]] = {}
    for kind, (view, m) in hits.items():
        if view not in derived:
            assigns = _assignments(view)
            derived[view] = [_derived(assigns, names) for names in params]
        regions = [_region(view, mm, kind) for mm in m.re.finditer(view)]
        for pos, seen in enumerate(derived[view]):
            if seen and any(_js_request_verdict(kind, view, r, seen) for r in regions):
                out.setdefault(kind, set()).add(pos)
    return out


_CALL_RX = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)\s*(?:<[^<>()]*>)?\(")


class JsCaller:
    """One JS/TS function as a caller: analysed once, then asked about each helper it calls."""

    def __init__(self, text: str) -> None:
        assigns = _assignments(text)
        self.request = _js_tainted(text)
        self.params = [_derived(assigns, names) for names in _js_params(text)]
        self.calls: dict[str, list[list[str]]] = {}
        for m in _CALL_RX.finditer(text):
            if not re.search(r"\bfunction\s+$", text[max(0, m.start() - 16) : m.start()]):
                self.calls.setdefault(m[1], []).append(_split_args(text, m.end()))

    def feed(self, name: str, helper: JsHelper) -> tuple[set[str], JsHelper]:
        """Calls of ``name``: (kinds fed with request data, kinds fed by own parameters)."""
        fed: set[str] = set()
        reach: JsHelper = {}
        for args in self.calls.get(name, ()):
            for kind, positions in helper.items():
                for i in positions:
                    if i >= len(args):
                        continue
                    arg = args[i]
                    if kind in ("xss", "dom_xss"):
                        arg = _JS_HTML_SANITIZER.sub("0", arg)
                    if _js_sees(arg, self.request):
                        fed.add(kind)
                    for pos, seen in enumerate(self.params):
                        if seen and _js_sees(arg, seen, _NEVER):
                            reach.setdefault(kind, set()).add(pos)
        return fed, reach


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
    imports: dict[str, str] | None = None,
) -> dict[str, str]:
    """Map each matched sink signal to "tainted" or "constant"."""
    if language == "python":
        return _python_taint(text, kinds, decorators or [], frozenset(sql_consts or ()), imports)
    return _token_taint({k: matches[k] for k in kinds if k in matches}) | {
        k: "tainted" for k in kinds if k not in matches
    }
