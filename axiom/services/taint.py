"""Intra-function taint: is a security sink's argument attacker-influenced? (unknown => tainted)."""

from __future__ import annotations

import ast
import re
import textwrap

SINKS = frozenset(
    {
        "eval_call", "exec_call", "os_system", "shell_true", "sql_format", "sql_concat",
        "pickle_load", "yaml_unsafe_load", "path_traversal", "js_dynamic_code",
        "js_child_process", "c_system", "java_exec", "go_exec_command", "rust_command",
    }
)  # fmt: skip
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


def _params(tree: ast.AST) -> set[str]:
    return {
        a.arg
        for n in ast.walk(tree)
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


def _const_names(tree: ast.AST) -> set[str]:
    """Names whose every binding in the function is a constant expression.

    UPPER_CASE names never bound locally are treated as module constants.
    Parameters and loop/with targets are never constant.
    """
    params = _params(tree)
    bindings: dict[str, list[ast.AST | None]] = {}
    for n in ast.walk(tree):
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
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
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
    if kind == "sql_format" and last in ("execute", "executemany"):
        return first  # bound parameters (2nd arg) are safe by design
    if kind == "path_traversal" and last in _PATH_FNS:
        return rest
    return None


_SQL_WORD = re.compile(r"(?i)^\s*(?:SELECT|INSERT|UPDATE|DELETE)\b")


def _sql_builds(tree: ast.AST) -> list[list[ast.expr]]:
    """SQL strings assembled with f-strings, `+`, `%` or `.format` (python sql_concat)."""

    def has_sql(e: ast.AST) -> bool:
        return any(
            isinstance(c, ast.Constant) and isinstance(c.value, str) and _SQL_WORD.match(c.value)
            for c in ast.walk(e)
        )

    out: list[list[ast.expr]] = []
    for n in ast.walk(tree):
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


def _python_taint(text: str, kinds: list[str]) -> dict[str, str]:
    try:
        tree = ast.parse(textwrap.dedent(text))
    except (SyntaxError, ValueError, RecursionError):
        return dict.fromkeys(kinds, "tainted")
    const = _const_names(tree)
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    out: dict[str, str] = {}
    for kind in kinds:
        if kind == "sql_concat":
            hits = _sql_builds(tree)
        else:
            hits = [a for c in calls if (a := _sink_args(kind, c)) is not None]
        constant = bool(hits) and all(_is_const(e, const) for a in hits for e in a)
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


def _token_taint(matches: dict[str, tuple[str, re.Match[str]]]) -> dict[str, str]:
    """Non-Python heuristic: literal-only arguments are constant, any identifier is tainted."""
    out: dict[str, str] = {}
    for kind, (text, m) in matches.items():
        raw = _region(text, m, kind)
        # Template interpolations are code: keep them before blanking string literals.
        inner = " ".join(_INTERP_RX.findall(raw))
        region = _STR_RX.sub('""', raw) + " " + inner
        # identifiers after `.` (method chains, fields) are not data roots; bare ones are
        idents = re.findall(r"(?<![\w$.])[A-Za-z_$][\w$]*", region)
        out[kind] = "tainted" if any(t not in _IGNORE for t in idents) else "constant"
    return out


def analyze(
    language: str, text: str, kinds: list[str], matches: dict[str, tuple[str, re.Match[str]]]
) -> dict[str, str]:
    """Map each matched sink signal to "tainted" or "constant"."""
    if language == "python":
        return _python_taint(text, kinds)
    return _token_taint({k: matches[k] for k in kinds if k in matches}) | {
        k: "tainted" for k in kinds if k not in matches
    }
