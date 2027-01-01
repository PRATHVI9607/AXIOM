# What the names in a Python function can mean, by Python's own scoping rules (ast and symtable).
"""Dead code asks which functions a piece of code may use. A local variable, `json.load` or
`self.close` of an unrelated class spells a function's name without using it."""

from __future__ import annotations

import ast
import functools
import importlib
import re
import symtable
import typing
import warnings
from dataclasses import dataclass, field

_IMPORT = re.compile(
    r"^[ \t]*((?:from[ \t]+[\w.]+[ \t]+)?import[ \t]+(?:\([^)]*\)|[^\n;#]+))", re.M
)
_BY_NAME = {"getattr", "hasattr", "setattr", "delattr", "methodcaller", "attrgetter"}


@dataclass
class Names:
    """Names a function uses, by what they can refer to."""

    plain: set[str] = field(default_factory=set)  # bare, bound outside the function
    imported: set[str] = field(default_factory=set)  # imported inside the function
    own: set[str] = field(default_factory=set)  # self.x, cls.x
    prefixes: set[str] = field(default_factory=set)  # getattr(x, f"visit_{kind}")
    attrs: set[tuple[str, str]] = field(default_factory=set)  # (name the chain starts at | "", x)


def names_of(source: str) -> Names | None:
    """The names a function's source uses; None when it does not parse."""
    out = Names()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # invalid escapes in the analysed code
            tree = ast.parse(source)
            scopes = [symtable.symtable(source, "<function>", "exec")]
    except (SyntaxError, ValueError, RecursionError):
        return None
    top = scopes[0]
    local: set[str] = set()
    for scope in scopes:  # grows as it goes
        scopes.extend(scope.get_children())
        for symbol in scope.get_symbols():
            if scope is not top and symbol.is_local():
                local.add(symbol.get_name())
            if symbol.is_referenced() and (
                scope is top or symbol.is_global() or symbol.is_namespace()
            ):
                out.plain.add(symbol.get_name())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            out.imported.update(a.name for a in node.names)
        elif isinstance(node, ast.Attribute):
            start: ast.expr = node.value
            if isinstance(start, ast.Name) and start.id in ("self", "cls"):
                out.own.add(node.attr)
                continue
            while isinstance(start, ast.Attribute):
                start = start.value
            name = start.id if isinstance(start, ast.Name) else ""
            out.attrs.add(("" if name in local else name, node.attr))
        elif isinstance(node, ast.Call):
            called = node.func.attr if isinstance(node.func, ast.Attribute) else None
            called = node.func.id if isinstance(node.func, ast.Name) else called
            if called in _BY_NAME:
                out.attrs.update(("", s) for a in node.args for s in _words(a))
                out.prefixes.update(p for a in node.args[1:] if len(p := built_prefix(a)) > 2)
    return out


def built_prefix(node: ast.AST) -> str:
    """The fixed start of a string built on the spot: f"a_{x}", "a_%s" % x, "a_" + x, format."""
    while not isinstance(node, ast.Constant):
        if isinstance(node, ast.JoinedStr) and node.values:
            node = node.values[0]
        elif isinstance(node, ast.BinOp):
            node = node.left
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            node = node.func.value
        else:
            return ""
    return re.split(r"[%{]", node.value)[0] if isinstance(node.value, str) else ""


def _words(node: ast.AST) -> set[str]:
    value = node.value if isinstance(node, ast.Constant) else None
    return set(re.findall(r"\w+", value)) if isinstance(value, str) else set()


def imports_of(text: str) -> dict[str, tuple[str, str]]:
    """local name -> (module as written, name in it or "") of every import statement; a star
    import is listed as "*"."""
    out: dict[str, tuple[str, str]] = {}
    for statement in _IMPORT.findall(text) if "import" in text else ():
        try:
            node = ast.parse(statement.replace("\\\n", " ").rstrip("\\ ")).body[0]
        except (SyntaxError, ValueError):
            continue
        if isinstance(node, ast.Import):
            for a in node.names:
                out[a.asname or a.name.split(".")[0]] = (a.name, "")
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                out[a.asname or a.name] = ("." * node.level + (node.module or ""), a.name)
    return out


def strings_of(text: str, wanted: set[str]) -> dict[str, list[int]] | None:
    """wanted word -> lines of the string literals spelling it, docstrings not counted. None:
    the file does not parse."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return None
    out: dict[str, list[int]] = {}
    prose = {
        id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)
    }  # a string that is a statement of its own says nothing to the program
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and id(node) not in prose:
            for word in _words(node) & wanted:
                out.setdefault(word, []).append(node.lineno)
    return out


# standard modules whose classes can be asked what they have; importing them does nothing else
_STANDARD = {
    "abc", "argparse", "ast", "asyncio", "builtins", "collections", "collections.abc",
    "configparser", "contextlib", "dataclasses", "datetime", "enum", "html.parser",
    "http.cookiejar", "http.cookies", "http.server", "io", "json", "logging", "logging.handlers",
    "queue", "socketserver", "string", "textwrap", "threading", "types", "typing", "unittest",
}  # fmt: skip
# methods a standard base finds by building their name: visit_Call, do_GET, test_x
_BUILT_NAMES = ("visit_", "do_", "test", "handle_", "complete_", "help_")


@functools.lru_cache(maxsize=8192)
def standard_base_calls(module: str, name: str, method: str) -> bool | None:
    """Whether the standard class `name` of `module` may call `method` of a subclass: only if it
    has that method itself or builds its name. None: not a class we know."""
    if module not in _STANDARD:
        return None
    try:
        cls = getattr(importlib.import_module(module), name, None)
    except ImportError:
        return None
    if name == "NamedTuple":
        cls = tuple
    elif name == "TypedDict":
        cls = dict
    elif not isinstance(cls, type):
        origin = typing.get_origin(cls)  # typing.Dict, typing.Mapping
        if origin is None:
            return None
        cls = origin
    return hasattr(cls, method) or method.startswith(_BUILT_NAMES)


_TOKENS = re.compile(r"#[^\n]*|\"[^\"\n]*\"|'[^'\n]*'|\w+|[()\[\]{},*]")
_PARAMETERS = re.compile(r"\bdef\s+\w+\s*(?:\[[^\]]*\])?\(")


def parameters(text: str) -> list[str]:
    """The positional parameters of the Python function `text` by name, without `self`."""
    if not (m := _PARAMETERS.search(text)):
        return []
    names: list[str] = []
    depth, name = 0, ""
    for token in _TOKENS.finditer(text, m.end()):
        t = token[0]
        if t in "([{":
            depth += 1
        elif t in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and t == ",":
            name = ""
        elif depth == 0 and t == "*":
            return names[1:] if names[:1] in (["self"], ["cls"]) else names
        elif depth == 0 and not name and (t[0].isalpha() or t[0] == "_"):
            name = t
            names.append(t)
    return names[1:] if names[:1] in (["self"], ["cls"]) else names
