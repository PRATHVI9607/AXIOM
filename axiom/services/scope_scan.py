"""Names a function binds (parameters, locals) and their annotated types."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from axiom.services.ast_service import ParsedFunction, get_parser

_PY_BIND = """
(parameters (identifier) @b)
(lambda_parameters (identifier) @b)
(default_parameter name: (identifier) @b)
(typed_parameter . (identifier) @b type: (type) @t)
(typed_default_parameter name: (identifier) @b type: (type) @t)
(list_splat_pattern (identifier) @b)
(dictionary_splat_pattern (identifier) @b)
(assignment left: (identifier) @b !type)
(assignment left: (identifier) @b type: (type) @t)
(pattern_list (identifier) @b)
(tuple_pattern (identifier) @b)
(for_statement left: (identifier) @b)
(for_in_clause left: (identifier) @b)
(as_pattern_target (identifier) @b)
(named_expression name: (identifier) @b)
(global_statement (identifier) @g)
(nonlocal_statement (identifier) @g)
"""
_JS_PARAMS = """
(formal_parameters (identifier) @b)
(formal_parameters (assignment_pattern left: (identifier) @b))
"""
_JS_BIND = """
(arrow_function parameter: (identifier) @b)
(variable_declarator name: (identifier) @b)
(shorthand_property_identifier_pattern) @b
(pair_pattern value: (identifier) @b)
(array_pattern (identifier) @b)
(rest_pattern (identifier) @b)
(catch_clause parameter: (identifier) @b)
"""
_TS_BIND = """
(required_parameter pattern: (identifier) @b !type)
(required_parameter pattern: (identifier) @b type: (type_annotation (_) @t))
(optional_parameter pattern: (identifier) @b !type)
(optional_parameter pattern: (identifier) @b type: (type_annotation (_) @t))
(variable_declarator name: (identifier) @b type: (type_annotation (_) @t))
"""
_QUERIES = {
    "python": _PY_BIND,
    "javascript": _JS_PARAMS + _JS_BIND,
    "typescript": _JS_BIND + _TS_BIND,
    "tsx": _JS_BIND + _TS_BIND,
}


@dataclass
class Scope:
    """What one function body says about its names (nested functions excluded)."""

    bound: set[str] = field(default_factory=set)  # parameters and local variables
    types: dict[str, str] = field(default_factory=dict)  # name -> annotated class (dotted)


def _type_name(text: str) -> str:
    """Class named by an annotation: `Foo`, `mod.Foo`, `Foo | None`, `Optional["Foo"]`; else ""."""
    text = text.replace('"', "").replace("'", "").strip()
    for wrapper in ("Optional[", "typing.Optional["):
        if text.startswith(wrapper) and text.endswith("]"):
            text = text[len(wrapper) : -1]
    parts = [p.strip() for p in text.split("|")]
    parts = [p for p in parts if p not in ("None", "null", "undefined")]
    if len(parts) != 1:
        return ""
    name = parts[0].split("[", 1)[0].split("<", 1)[0]
    ok = all(p.isidentifier() for p in name.split("."))
    return name if ok and name not in ("Any", "object", "any", "unknown") else ""


@cache
def _query(grammar: str, parser: Any) -> Any:
    from tree_sitter import Query

    return Query(parser.language, _QUERIES[grammar])


def scan_scope(fn: ParsedFunction, children: Sequence[tuple[int, int]] = ()) -> Scope:
    """Scope of `fn`; `children` are the line spans of functions nested in it."""
    out = Scope()
    grammar = "tsx" if fn.file_path.lower().endswith(".tsx") else fn.language
    if grammar not in _QUERIES or (parser := get_parser()._parser_for(grammar)) is None:
        return out
    from tree_sitter import QueryCursor

    source = fn.source_text.encode("utf-8", "replace")
    root = parser.parse(source).root_node
    if root.has_error and fn.language != "python":  # a bare method only parses inside a class
        wrapped = parser.parse(b"class _{" + source + b"\n}").root_node
        if not wrapped.has_error:
            root = wrapped

    def text(n: Any) -> str:
        return n.text.decode("utf-8", "replace")  # type: ignore[no-any-return]

    outer: set[str] = set()  # `global x` / `nonlocal x`: assigned here, bound elsewhere
    for _, caps in QueryCursor(_query(grammar, parser)).matches(root):
        node = (caps["b"] if "b" in caps else caps["g"])[0]
        line = fn.start_line + node.start_point[0]
        if any(a <= line <= b for a, b in children):
            continue
        if "g" in caps:
            outer.add(text(node))
        else:
            name = text(node)
            out.bound.add(name)
            if "t" in caps and (cls := _type_name(text(caps["t"][0]))):
                out.types.setdefault(name, cls)
    out.bound -= outer
    return out
