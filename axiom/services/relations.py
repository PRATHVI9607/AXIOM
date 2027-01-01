# The unified relation graph (calls, refs, artifact producer/consumer) and what can be read off it.
"""`relations` is one edge set: `source` depends on `target` because it calls or references it,
or consumes an artifact the target produces. Only calls and references make a function live; an
artifact edge is evidence about a dead one, not a way to run it. Orphan consumers
and dead artifacts are repository-wide checks, deliberately generous about what counts as a
producer or consumer. Audit-side: every function is summarised, nothing here is lazy.
"""

from __future__ import annotations

import ast
import importlib.util
import math
import warnings
from collections.abc import Iterable
from dataclasses import dataclass

from axiom.services.effects import CONSUMED, PRODUCED, Program, ancestors, dynamic
from axiom.services.gnn_service import CALLS, REF, IntentGraph

_ORM_BASES = frozenset({"Model", "Base", "DeclarativeBase", "SQLModel"})
_LINKS = ("state", "config", "table", "file", "event", "topic", "route")


@dataclass(frozen=True)
class Relation:
    """`source` depends on `target`."""

    source: str
    target: str
    kind: str  # "calls", "ref", or the artifact kind
    artifact: str = ""
    confidence: float = 1.0
    weight: float = 1.0  # confidence, discounted by how many functions share the artifact


def _confidence(produced: str, consumed: str) -> float:
    kind = produced.split(":", 1)[0]
    if dynamic(produced) or dynamic(consumed):
        return 0.2
    if "{}" in produced:
        return 0.5
    if produced == consumed:
        return 1.0 if kind in ("state", "config", "route") else 0.8
    return 0.7


def _artifacts(program: Program) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """artifact -> producers, artifact -> consumers, from the facts of every function."""
    for fid in program.functions:
        program.summary(fid)
    producers: dict[str, list[str]] = {}
    consumers: dict[str, list[str]] = {}
    for index, kinds in ((producers, PRODUCED), (consumers, CONSUMED)):
        for kind in kinds:
            for f in program.store.by_kind(kind):
                index.setdefault(f.object, []).append(f.subject)
    return producers, consumers


def relations(
    graph: IntentGraph, program: Program, include_dynamic: bool = False
) -> list[Relation]:
    """Call, reference and artifact edges; one per (source, target, kind, artifact).

    `include_dynamic` adds what code alone cannot prove: artifacts named at run time, and rows
    a test may or may not have written by going through code it does not call (an HTTP client).
    """
    out = [
        Relation(
            e.source,
            e.target,
            "calls" if e.type == CALLS else "ref",
            confidence=float(e.weight),
            weight=float(e.weight),
        )
        for e in graph.call_edges(include_guessed=False)
        if e.type in (CALLS, REF)
    ]
    runs: dict[str, set[str]] = {}  # test -> what it reaches by calls
    producers, consumers = (
        {
            key: users
            for key, users in index.items()
            if key.split(":", 1)[0] in _LINKS and (include_dynamic or not dynamic(key))
        }
        for index in _artifacts(program)
    )
    for consumed, users in consumers.items():
        for produced in program.matching(consumed, producers):
            kind = produced.split(":", 1)[0]
            confidence = _confidence(produced, consumed)
            fan = len(users) * len(producers[produced])
            out += [
                Relation(user, maker, kind, produced, confidence, confidence / (1 + math.log(fan)))
                for user in users
                for maker in producers[produced]
                if user != maker
                and program.visible(produced, maker, user)
                and not _never_runs_for(program, maker, user)
                and (include_dynamic or not _unseen_by(program, out, runs, kind, maker, user))
            ]
    return out


def _never_runs_for(program: Program, maker: str, user: str) -> bool:
    """A test's database is empty of what a management command writes unless it calls it."""
    p, c = program.functions[maker], program.functions[user]
    return (
        "/management/commands/" in p.file_path
        and c.file_path in program.tests
        and "call_command" not in program.modules.get(c.file_path, "")
    )


def _unseen_by(
    program: Program,
    edges: list[Relation],
    runs: dict[str, set[str]],
    kind: str,
    maker: str,
    user: str,
) -> bool:
    """A test's database starts empty: it holds what the test's own code writes."""
    c, p = program.functions[user], program.functions[maker]
    if kind != "table" or c.file_path not in program.tests or p.file_path in program.tests:
        return False
    if user not in runs:
        runs[user] = liveness(edges, [user])  # calls and refs only, whatever `edges` holds
    return maker not in runs[user]


def liveness(edges: Iterable[Relation], roots: Iterable[str]) -> set[str]:
    """Functions reachable from `roots` by calls and references (value flow included). A
    function nothing calls never runs, so it produces nothing: artifact edges do not count."""
    after: dict[str, list[str]] = {}
    for e in edges:
        if e.kind in ("calls", "ref"):
            after.setdefault(e.source, []).append(e.target)
    live = set(roots)
    todo = list(live)
    while todo:
        for target in after.get(todo.pop(), ()):
            if target not in live:
                live.add(target)
                todo.append(target)
    return live


def fed_by_dead(edges: Iterable[Relation], live: set[str]) -> dict[str, set[str]]:
    """Unreached functions that produce what live ones consume -> those artifacts: a reason to
    put a dead-code finding in a lower band, since it may be reached in a way not seen."""
    out: dict[str, set[str]] = {}
    for e in edges:
        if e.artifact and e.source in live and e.target not in live:
            out.setdefault(e.target, set()).add(e.artifact)
    return out


class _Names(ast.NodeVisitor):
    """Every attribute stored or loaded anywhere, and every string that could name one."""

    def __init__(self) -> None:
        self.stored: set[str] = set()
        self.loaded: set[str] = set()
        self.strings: set[str] = set()
        self.dynamic: set[str] = set()  # classes that define attributes at run time
        self.declared: set[str] = set()  # class-body names, methods included

    def visit_Attribute(self, node: ast.Attribute) -> None:
        (self.loaded if isinstance(node.ctx, ast.Load) else self.stored).add(node.attr)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Attribute):
            self.loaded.add(node.target.attr)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            self.strings.update(node.value.split() if len(node.value) < 200 else ())

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for s in node.body:
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                self.declared.add(s.name)
                if s.name in ("__getattr__", "__getattribute__", "__setstate__"):
                    self.dynamic.add(node.name)
            elif isinstance(s, (ast.Assign, ast.AnnAssign)):
                targets = s.targets if isinstance(s, ast.Assign) else [s.target]
                self.declared.update(t.id for t in targets if isinstance(t, ast.Name))
        text = ast.dump(node)
        if any(s in text for s in ("id='setattr'", "attr='__dict__'", "id='vars'")):
            self.dynamic.add(node.name)
        self.generic_visit(node)


def _survey(modules: Iterable[str]) -> _Names:
    names = _Names()
    for source in modules:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                names.visit(ast.parse(source))
        except (SyntaxError, ValueError, RecursionError):
            continue
    return names


def _framework_settings() -> set[str]:
    spec = importlib.util.find_spec("django")
    if spec is None or not spec.submodule_search_locations:
        return set()
    try:
        path = f"{spec.submodule_search_locations[0]}/conf/global_settings.py"
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
    except (OSError, SyntaxError):
        return set()
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}


def _closed(program: Program, cls: str, names: _Names) -> bool:
    """Whether every base of `cls` is in the repository (so its attributes are all visible)."""
    todo, seen = [cls], set()
    while todo:
        c = todo.pop()
        if c in seen or c == "object":
            continue
        seen.add(c)
        if c in names.dynamic or c not in program.bases:
            return False
        bases = [b.rsplit(".", 1)[-1].split("[")[0] for b in program.bases[c]]
        if c in bases:  # `class TextWrapper(textwrap.TextWrapper)`: the base is not ours
            return False
        todo += bases
    return True


def orphan_consumers(
    program: Program, external: frozenset[str] = frozenset()
) -> list[tuple[str, str]]:
    """(artifact, consumer) for what is consumed and nowhere produced: fields of classes whose
    bases are all local (no ORM model, no `setattr`), and `settings.X` (given a settings
    module). `external` names what is provided from outside the code, as artifact keys.

    Not routes: urls.py tables, `add_url_rule` and mount prefixes are not modelled, and every
    orphan route hand-checked on flask and PyGoat was one of those.
    """
    names = _survey(program.modules.values())
    assigned = names.stored | names.declared | names.strings
    settings = {
        n
        for path in program.modules
        if "settings" in program.module_name(path)
        for n in program.module_globals(path)
    }
    known = settings | _framework_settings()
    out = []
    for key, users in _artifacts(program)[1].items():
        kind, _, name = key.partition(":")
        for fid in users:
            if kind == "state":
                owner, _, field = name.split("[")[0].rpartition(".")
                cls = owner.rsplit(".", 1)[-1]
                missing = (
                    cls in program.bases
                    and not field.startswith("__")
                    and field not in assigned
                    and not (ancestors(cls, program.bases) & _ORM_BASES)
                    and _closed(program, cls, names)
                )
            elif kind == "config":
                missing = bool(settings) and name.isupper() and name not in known
                missing &= f"settings.{name}" in program.functions[fid].source_text
            else:
                continue
            if missing and key not in external:
                out.append((key, fid))
    return sorted(out)


def dead_artifacts(program: Program) -> list[tuple[str, str]]:
    """(artifact, producer) for what is produced and nowhere consumed: fields never loaded or
    named by any string, and events and topics with no listener."""
    names = _survey(program.modules.values())
    used = names.loaded | names.strings
    producers, consumed = _artifacts(program)
    out = []
    for key, makers in producers.items():
        kind, _, name = key.partition(":")
        for fid in makers:
            if kind == "state":
                owner, _, field = name.split("[")[0].rpartition(".")
                cls = owner.rsplit(".", 1)[-1]
                dead = (
                    cls in program.bases
                    and field not in used
                    and not field.startswith("__")
                    and _closed(program, cls, names)
                )
            else:
                dead = kind in ("event", "topic") and key not in consumed
            if dead:
                out.append((key, fid))
    return sorted(out)
