"""Names a function binds, their types, and the names it passes around as values."""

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
(typed_parameter . (identifier) @b)
(typed_default_parameter name: (identifier) @b)
(list_splat_pattern (identifier) @b)
(dictionary_splat_pattern (identifier) @b)
(assignment left: (identifier) @b)
(pattern_list (identifier) @b)
(tuple_pattern (identifier) @b)
(for_statement left: (identifier) @b)
(for_in_clause left: (identifier) @b)
(as_pattern_target (identifier) @b)
(named_expression name: (identifier) @b)
(class_definition name: (identifier) @b)
(import_statement name: (dotted_name . (identifier) @m))
(import_from_statement name: (dotted_name (identifier) @m))
(aliased_import alias: (identifier) @m)
(global_statement (identifier) @g)
(nonlocal_statement (identifier) @g)
"""
_PY_VALUE = """
(argument_list [(identifier) (attribute)] @v)
(keyword_argument value: [(identifier) (attribute)] @v)
(default_parameter value: [(identifier) (attribute)] @v)
(typed_default_parameter value: [(identifier) (attribute)] @v)
(pair value: [(identifier) (attribute)] @v)
(list [(identifier) (attribute)] @v)
(tuple [(identifier) (attribute)] @v)
(set [(identifier) (attribute)] @v)
(expression_list [(identifier) (attribute)] @v)
(assignment right: [(identifier) (attribute)] @v)
(return_statement [(identifier) (attribute)] @v)
(yield [(identifier) (attribute)] @v)
(lambda body: [(identifier) (attribute)] @v)
(conditional_expression [(identifier) (attribute)] @v)
(boolean_operator [(identifier) (attribute)] @v)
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
(assignment_expression left: (identifier) @a)
"""
_TS_BIND = """
(required_parameter pattern: (identifier) @b)
(optional_parameter pattern: (identifier) @b)
"""
_JS_VALUE = """
(arguments [(identifier) (member_expression)] @v)
(pair value: [(identifier) (member_expression)] @v)
(array [(identifier) (member_expression)] @v)
(assignment_expression right: [(identifier) (member_expression)] @v)
(variable_declarator value: [(identifier) (member_expression)] @v)
(return_statement [(identifier) (member_expression)] @v)
(ternary_expression [(identifier) (member_expression)] @v)
(binary_expression [(identifier) (member_expression)] @v)
(shorthand_property_identifier) @v
"""
_JSX_VALUE = "(jsx_expression [(identifier) (member_expression)] @v)"
_QUERIES = {
    "python": _PY_BIND + _PY_VALUE,
    "javascript": _JS_PARAMS + _JS_BIND + _JS_VALUE + _JSX_VALUE,
    "typescript": _JS_BIND + _TS_BIND + _JS_VALUE,
    "tsx": _JS_BIND + _TS_BIND + _JS_VALUE + _JSX_VALUE,
}


@dataclass
class Scope:
    """What one function body says about its names (nested functions excluded)."""

    bound: set[str] = field(default_factory=set)  # parameters and local variables
    imported: set[str] = field(default_factory=set)  # names bound by an import inside it
    bindings: dict[str, list[Any]] = field(default_factory=dict)  # name -> binding nodes
    python: bool = False  # the language of the annotations
    values: set[tuple[str, str]] = field(default_factory=set)  # (base, name) used as a value

    def type_of(self, name: str) -> str:
        """Class of `name`, only when every binding of it agrees on one. Worked out on demand:
        resolution asks about few of the names a function binds."""
        nodes = self.bindings.get(name, ())
        kinds = {k for n in nodes if (k := _binding_type(n, self.python)) is not None}
        return str(kinds.pop()) if len(kinds) == 1 else ""

    def constructed(self, name: str) -> bool:
        """Every binding of `name` here is `name = Foo()` (or None)."""
        values = [
            n.parent.child_by_field_name("right")
            for n in self.bindings.get(name, ())
            if n.parent.type in ("assignment", "named_expression")
        ]
        if len(values) != len(self.bindings.get(name, ())):  # a parameter, a loop variable...
            return False
        kinds = [v and (v.type == "none" or _constructed(v)) for v in values]
        return all(kinds) and any(v.type != "none" for v in values)


def _type_name(text: str, python: bool) -> str:
    """Class named by an annotation: `Foo`, `mod.Foo`, `Foo | None`, `Optional["Foo"]`; else "".
    `Foo[int]` is a Foo in Python; in TypeScript `Foo[]` is an array and `Foo["k"]` a member."""
    text = text.replace('"', "").replace("'", "").lstrip(": ").strip()
    for wrapper in ("Optional[", "typing.Optional["):
        if text.startswith(wrapper) and text.endswith("]"):
            text = text[len(wrapper) : -1]
    parts = [p.strip() for p in text.split("|")]
    parts = [p for p in parts if p not in ("None", "null", "undefined")]
    if len(parts) != 1:
        return ""
    if not python and parts[0].endswith("]"):
        return ""
    name = parts[0].split("[" if python else "<", 1)[0]
    ok = all(p.isidentifier() for p in name.split("."))
    return name if ok and name not in ("Any", "object", "any", "unknown") else ""


def _constructed(node: Any) -> str:
    """Class a binding's right-hand side constructs: `Foo()`, `new mod.Foo()`; else ""."""
    if node.type not in ("call", "call_expression", "new_expression"):
        return ""
    callee = node.child_by_field_name("function") or node.child_by_field_name("constructor")
    name = callee.text.decode("utf-8", "replace") if callee is not None else ""
    parts = name.split(".")
    return name if parts[-1][:1].isupper() and all(p.isidentifier() for p in parts) else ""


def _binding_type(node: Any, python: bool) -> str | None:
    """Class this one binding gives its name; "" if unknown, None if it says nothing."""
    parent = node.parent
    if (annotation := parent.child_by_field_name("type")) is not None:
        first = parent.child_by_field_name("name") or parent.child_by_field_name("left")
        first = first or parent.child_by_field_name("pattern") or parent.named_children[0]
        if first == node:
            return _type_name((annotation.text or b"").decode("utf-8", "replace"), python)
    if parent.type in ("assignment", "named_expression", "variable_declarator"):
        target = parent.child_by_field_name("left") or parent.child_by_field_name("name")
    elif parent.type == "assignment_expression":
        target = parent.child_by_field_name("left")
    else:
        return ""  # parameter, loop variable, unpacking...
    if target != node:
        return ""
    value = parent.child_by_field_name("right") or parent.child_by_field_name("value")
    if value is None or value.type in ("none", "null", "undefined"):
        return None
    return _constructed(value)


@cache
def _query(grammar: str, language: Any) -> Any:
    """Keyed on the shared language: parsers are per thread and would each pin a copy."""
    from tree_sitter import Query

    return Query(language, _QUERIES[grammar])


def scan_scope(fn: ParsedFunction, children: Sequence[tuple[int, int]] = ()) -> Scope:
    """Scope of `fn`; `children` are the line spans of functions nested in it."""
    out = Scope(python=fn.language == "python")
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

    outer: set[str] = set()  # `global x` / `nonlocal x`: assigned here, bound elsewhere
    captures = QueryCursor(_query(grammar, parser.language)).captures(root)
    for tag, nodes in captures.items():
        for node in nodes:
            if children:
                line = fn.start_line + node.start_point[0]
                if any(a <= line <= b for a, b in children):
                    continue
            name = (node.text or b"").decode("utf-8", "replace")
            if tag == "v":
                base, _, name = name.rpartition(".")
                out.values.add((base, name))
            elif tag == "g":
                outer.add(name)
            elif tag == "m":
                out.imported.add(name)
            else:
                if tag == "b":
                    out.bound.add(name)
                out.bindings.setdefault(name, []).append(node)
    out.bound -= outer
    return out
