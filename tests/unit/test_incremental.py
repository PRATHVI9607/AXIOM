# The incremental build after an edit must equal a full re-analysis of the same files.
from __future__ import annotations

import random

from axiom.services.ast_service import ParsedFunction, get_parser
from axiom.services.gnn_service import BuildMemo, GNNEngine, IntentGraph
from axiom.services.predict_service import FailurePredictor

NAMES = ("load", "save", "check", "render", "fetch", "run")
CLASSES = ("Base", "Store", "View")
EDITS = 120


def _statement(rng: random.Random, language: str) -> str:
    name, cls = rng.choice(NAMES), rng.choice(CLASSES)
    if language == "javascript":
        return rng.choice(
            (f"{name}(x);", f"this.{name}(x);", f"new {cls}().{name}();", "eval(x);", "x += 1;")
        )
    return rng.choice(
        (
            f"{name}(x)",
            f"self.{name}(x)",
            f"{cls}().{name}()",
            f"obj = {cls}()\n        obj.{name}(x)",
            f"register({name})",
            f"db.execute('select ' + x)\n        {name}(x)",
            "eval(x)",
            "urlopen(x)",
            f"{name}(request.args['u'])",
            "x += 1",
            # function values, containers, overrides and calls no name spells
            "x()",
            f"{name}({rng.choice(NAMES)})",
            f"for h in [{name}, {rng.choice(NAMES)}]:\n            h(x)",
            f"self.hook = {name}",
            "self.hook(x)",
            f"y: list[{cls}] = x\n        for z in y:\n            z.{name}(x)",
            f"y: {cls} = x\n        len(y)\n        y.{name}",
        )
    )


def _python(rng: random.Random, modules: list[str]) -> str:
    out = []
    for module in rng.sample(modules, k=min(2, len(modules))):
        out.append(f"from pkg.{module} import {rng.choice(NAMES + CLASSES)}")
    for _ in range(rng.randrange(1, 4)):
        decorator = "@register\n" if rng.random() < 0.2 else ""
        body = "\n        ".join(_statement(rng, "python") for _ in range(rng.randrange(2, 6)))
        out.append(f"{decorator}def {rng.choice(NAMES)}(x, self=None):\n        {body}")
    if rng.random() < 0.6:
        base = rng.choice(("", "(Base)", "(Store)"))
        methods = []
        for name in rng.sample(NAMES, k=rng.randrange(1, 4)):
            stub = rng.random() < 0.2
            body = "raise NotImplementedError" if stub else _statement(rng, "python")
            if rng.random() < 0.15:
                methods.append("    @property")
            methods.append(f"    def {name}(self, x):\n        {body}")
        out.append(f"class {rng.choice(CLASSES)}{base}:\n" + "\n".join(methods))
    return "\n\n".join(out) + "\n"


def _javascript(rng: random.Random) -> str:
    out = []
    for name in rng.sample(NAMES, k=rng.randrange(1, 4)):
        body = " ".join(_statement(rng, "javascript") for _ in range(rng.randrange(1, 3)))
        out.append(f"export function {name}(x) {{ {body} }}")
    if rng.random() < 0.5:
        out.append(f"function html(v) {{ el.innerHTML = v; }}\nfunction {rng.choice(NAMES)}2() {{")
        out.append("  html(location.hash); }")
    return "\n".join(out) + "\n"


def _source(rng: random.Random, path: str, modules: list[str]) -> str:
    return _javascript(rng) if path.endswith(".js") else _python(rng, modules)


def _parse(path: str, source: str) -> list[ParsedFunction]:
    return get_parser().parse_file(path, source)


def _edit(rng: random.Random, sources: dict[str, str], modules: list[str]) -> str:
    """One random change to one file; returns its path."""
    kind = rng.choice(("rewrite", "line", "line", "line", "rename", "delete", "add"))
    path = rng.choice(sorted(sources))
    if kind == "add":
        path = f"/r/pkg/{rng.choice(('new', 'extra', 'more'))}.py"
        sources[path] = _source(rng, path, modules)
    elif kind == "delete" and len(sources) > 4:
        del sources[path]
    elif kind == "rename":
        sources[path] = sources[path].replace(rng.choice(NAMES), rng.choice(NAMES), 1)
    elif kind == "line":
        lines = sources[path].split("\n")
        bodies = [i for i, line in enumerate(lines) if line.startswith("        ")]
        if bodies and not path.endswith(".js"):
            i = rng.choice(bodies)
            lines[i] = "        " + _statement(rng, "python")
            sources[path] = "\n".join(lines)
        else:
            sources[path] = _source(rng, path, modules)
    else:
        sources[path] = _source(rng, path, modules)
    return path


def _shape(graph: IntentGraph, functions: list[ParsedFunction]) -> dict[str, object]:
    return {
        "nodes": {i: (n.features, n.risk_score, n.start_line) for i, n in graph.nodes.items()},
        "edges": sorted((e.source, e.target, e.type, e.weight, e.confidence) for e in graph.edges),
        "called_by": {f.id: f.called_by for f in functions},
    }


def _flat(files: dict[str, list[ParsedFunction]]) -> list[ParsedFunction]:
    return [f for fns in files.values() for f in fns]


def test_incremental_build_equals_full_analysis() -> None:
    rng = random.Random(3)
    engine, predictor = GNNEngine(), FailurePredictor()
    modules = ["a", "b", "c", "d", "e"]
    paths = [f"/r/pkg/{m}.py" for m in modules] + ["/r/web/x.js", "/r/web/y.js"]
    sources = {p: _source(rng, p, modules) for p in paths}
    files = {p: _parse(p, s) for p, s in sources.items()}
    memo = BuildMemo()
    graph = engine.build_graph(_flat(files), memo=memo)
    edges = inferred = 0
    for step in range(EDITS):
        path = _edit(rng, sources, modules)
        if path in sources:
            files[path] = _parse(path, sources[path])
        else:
            del files[path]
        graph = engine.build_graph(_flat(files), memo=memo)
        got = _shape(graph, _flat(files))
        # from scratch, in the order a workspace scan takes the files
        fresh = _flat({p: _parse(p, sources[p]) for p in sorted(sources)})
        full = engine.build_graph(fresh)
        want = _shape(full, fresh)
        assert got == want, f"edit {step} of {path}"
        edges += len(graph.edges)
        inferred += sum(e.confidence in ("flow", "may") for e in graph.edges)
        target = rng.choice(list(graph.nodes)) if graph.nodes else None
        if target:
            blast = [
                {
                    (b["function_id"], b["risk_score"], b["hops"])
                    for b in predictor.predict_blast_radius(g, target, top_k=1000)
                }
                for g in (graph, full)
            ]
            assert blast[0] == blast[1], f"blast radius, edit {step}"
            assert predictor.affected(graph, target) == len(blast[0])
    assert edges > EDITS * 5  # the repo really does link up
    assert inferred > EDITS  # also through function values


def test_the_server_collects_garbage_in_larger_steps(client) -> None:
    """Never switched off: what it restores on shutdown is the process's own setting."""
    import gc

    from axiom.main import GC_THRESHOLDS

    assert gc.isenabled() and gc.get_threshold() == GC_THRESHOLDS
