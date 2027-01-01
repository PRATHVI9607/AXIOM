# Precision and recall of dead-code detection against coverage, reference search and git history.
"""Ground truth never comes from AXIOM: functions are enumerated with `ast` (production parses with
tree-sitter), executed lines come from each repo's own test suite under coverage, references from
an `ast` walk of every file, framework hooks from the live MRO, and history cases from functions
maintainers deleted as unused.

    python scripts/eval_dead_code.py --work DIR     # DIR: clones, venvs, coverage (reused)

Needs `uv` and network access on the first run. Run it in a memory-capped scope.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import importlib
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from evalcommon import (  # noqa: E402
    PINNED,
    ROOT,
    clustered,
    git,
    snapshot,
    write_result,
)

# (url, head): history is mined backwards from these commits.
HISTORY = {
    "click": ("https://github.com/pallets/click", "fb0a8e1a6283e5267478120a6cc0a01909fff3b0"),
    "requests": ("https://github.com/psf/requests", "c184a0aa7339f34552864ca8adcd1b9b5191e9ea"),
    "flask": ("https://github.com/pallets/flask", "49943b5a94413a530761350f04e896f76e8d620e"),
    # Not in the eval corpus and never used to tune AXIOM: held out.
    "jinja": ("https://github.com/pallets/jinja", "b09c8735acaa4c2672efd24a254c417c161c0ded"),
    "werkzeug": ("https://github.com/pallets/werkzeug", "8c997aa1b7b7ebdf837be46896f26e1ac5d57ef9"),
    "httpx": ("https://github.com/encode/httpx", "e347fb5e93b91f7cf63a575f595f33db8d90fe20"),
    # Held out for a round that was then tuned against its false positives: dev now.
    "marshmallow": ("https://github.com/marshmallow-code/marshmallow",
                    "af53a62edab7ae500662c3fcd0d624c8cb1dbfca"),
    "urllib3": ("https://github.com/urllib3/urllib3", "ef5335379ddafb8c40aa4427a77d8ff7b0e498ac"),
    "attrs": ("https://github.com/python-attrs/attrs", "b40b7ba38e8eae7cc326e538347955cc314fa961"),
    # Held out: chosen and committed before any run on them.
    "packaging": ("https://github.com/pypa/packaging", "2903858e691f5e135cd4b95c2f7667b942da90ae"),
    "structlog": ("https://github.com/hynek/structlog", "3403c4e52671e1945ba2cd354f5b69589c17ef38"),
    "prompt_toolkit": ("https://github.com/prompt-toolkit/python-prompt-toolkit",
                       "6c7fbc1080dd331a031a2be1f96d4ebc0421f7ea"),
}  # fmt: skip
HELD_OUT = ("packaging", "structlog", "prompt_toolkit")
# Coverage snapshots (precision). Everything not held out has been read case by case: it is dev.
SNAPSHOTS = {"dev": (*PINNED, "marshmallow", "urllib3", "attrs"), "held_out": HELD_OUT}
TEST_DEPS = {  # exact versions of the recorded run
    "click": ["pytest==9.2.0", "pytest-timeout==2.4.0"],
    "requests": ["pytest==9.2.0", "pytest-httpbin==2.1.0", "pytest-mock==3.17.0",
                 "trustme==1.2.1", "PySocks==1.7.1", "chardet==7.8.0"],
    "marshmallow": ["pytest==9.2.0", "simplejson"],
    "urllib3": ["pytest==9.2.0", "pytest-timeout==2.4.0", "pytest-socket", "trustme==1.2.1",
                "trio", "h2", "PySocks==1.7.1", "brotli", "zstandard", "httpx",
                "hypercorn", "quart", "quart-trio", "pyopenssl", "cryptography", "idna"],
    "attrs": ["pytest==9.2.0", "hypothesis", "pympler", "cloudpickle", "zope.interface"],
    "packaging": ["pytest==9.2.0", "pretend", "hypothesis", "tomli_w"],
    "structlog": ["pytest==9.2.0", "pretend", "freezegun", "pytest-asyncio", "time-machine",
                  "simplejson"],
    "prompt_toolkit": ["pytest==9.2.0", "wcwidth"],
    "flask": ["pytest==9.2.0", "asgiref==3.14.0", "python-dotenv==1.2.5"],
}  # fmt: skip
COVERAGE = "coverage==7.18.1"
BANDS = ("high", "medium", "low")
_REMOVAL = r"(remov|delet|drop|clean).{0,40}(unused|dead|obsolete|leftover|unnecessary)|unused"
_DECLARED = re.compile(r"\b(remov|delet|drop)\w*\b.{0,40}\b(unused|dead)\b", re.I)
_UNUSED_IMPORTS = re.compile(r"\b(unused|dead)\s+imports?\b", re.I)
_IGNORABLE = {"staticmethod", "classmethod", "property", "cached_property", "lru_cache", "cache",
              "wraps", "contextmanager", "asynccontextmanager", "setter", "overload"}  # fmt: skip
_DOTTED = re.compile(r"^[A-Za-z_][\w.]*(:[A-Za-z_][\w.]*)?$")
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "build", "dist", "__pycache__"}


@dataclass
class Def:
    """One function definition, as `ast` sees it."""

    path: str
    name: str
    qualname: str
    first: int  # first decorator line, or the def line
    line: int
    end: int
    body: range
    in_class: bool
    nested: bool
    decorators: list[str]


@dataclass
class Refs:
    """Who mentions which name across a repository."""

    code: dict[str, list[tuple[str, int]]] = field(default_factory=lambda: defaultdict(list))
    exported: set[str] = field(default_factory=set)  # imported or listed in __all__
    prefixes: set[str] = field(default_factory=set)  # getattr(self, f"visit_{kind}")


def is_test_path(rel: str) -> bool:
    """Test code is outside the dead-code question."""
    parts = rel.split("/")
    return any(p in ("tests", "test", "testing_utils") for p in parts[:-1]) or parts[-1].startswith(
        ("test_", "conftest")
    )


def declares_removal(subject: str) -> bool:
    """Whether a commit subject says it removes unused code, not merely unused imports."""
    return bool(_DECLARED.search(_UNUSED_IMPORTS.sub("imports", subject)))


def is_product(rel: str) -> bool:
    """Shipped code: tests, docs tooling, examples and benchmarks are outside the question."""
    outside = ("docs/", "examples/", "bench/", "benchmarks/")
    return not is_test_path(rel) and not rel.startswith(outside)


def files_under(root: Path, *suffixes: str) -> list[Path]:
    """Files of the repository, skipping environments and build output."""
    return [
        p
        for p in sorted(root.rglob("*"))
        if p.suffix in suffixes and p.is_file() and not _SKIP_DIRS & set(p.relative_to(root).parts)
    ]


def definitions(rel: str, tree: ast.AST) -> list[Def]:
    """Every function of a module with the facts the labelling rules need."""
    out: list[Def] = []

    def walk(node: ast.AST, scope: list[str], in_class: bool, nested: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, [*scope, child.name], True, nested)
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                body = child.body
                if ast.get_docstring(child) is not None and len(body) > 1:
                    body = body[1:]
                start = body[0].lineno
                if start <= child.lineno:  # `def f(): ...`: the def line runs at import
                    start = (child.end_lineno or child.lineno) + 1
                out.append(
                    Def(
                        rel,
                        child.name,
                        ".".join([*scope, child.name]),
                        min([d.lineno for d in child.decorator_list] + [child.lineno]),
                        child.lineno,
                        child.end_lineno or child.lineno,
                        range(start, (child.end_lineno or child.lineno) + 1),
                        in_class,
                        nested,
                        [
                            ast.unparse(d.func if isinstance(d, ast.Call) else d)
                            for d in child.decorator_list
                        ],
                    )
                )
                walk(child, [*scope, child.name], False, True)
            else:
                walk(child, scope, in_class, nested)

    walk(tree, [], False, False)
    return out


def add_references(refs: Refs, rel: str, tree: ast.AST) -> None:
    """Name loads, attribute accesses, identifier strings, imports, `__all__`, dynamic prefixes."""
    in_all: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AugAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                for c in ast.walk(node.value):
                    if isinstance(c, ast.Constant) and isinstance(c.value, str):
                        refs.exported.add(c.value)
                        in_all.add(id(c))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            refs.code[node.id].append((rel, node.lineno))
        elif isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Store):
            refs.code[node.attr].append((rel, node.end_lineno or node.lineno))
        elif isinstance(node, ast.ImportFrom | ast.Import):
            refs.exported.update(a.name.split(".")[-1] for a in node.names)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in in_all
            and _DOTTED.match(node.value)
        ):
            for word in re.split(r"[.:]", node.value):
                refs.code[word].append((rel, node.lineno))
        head: Any = None
        if isinstance(node, ast.JoinedStr) and node.values:
            head = node.values[0]
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Mod):
            head = node.left
        text = head.value if isinstance(head, ast.Constant) else None
        if isinstance(text, str) and (m := re.match(r"^([A-Za-z_]\w*_)(%[sd]|\{\w*\})?$", text)):
            refs.prefixes.add(m[1])


def scan(root: Path) -> tuple[list[Def], Refs, dict[str, list[Klass]]]:
    """All non-test definitions, and references from every file (tests count as references)."""
    defs: list[Def] = []
    refs = Refs()
    table: dict[str, list[Klass]] = defaultdict(list)
    for path in files_under(root, ".py"):
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, ValueError):
            continue
        add_references(refs, rel, tree)
        for name, found in classes(rel, tree).items():
            table[name] += found
        if is_product(rel):
            defs += definitions(rel, tree)
    for path in files_under(root, ".toml", ".cfg", ".ini"):
        for target in re.findall(r"[\w.]+:([A-Za-z_]\w*)", path.read_text(errors="replace")):
            refs.code[target].append((path.name, 0))  # entry points
    return defs, refs, table


@dataclass
class Klass:
    """A class statement: its bases, resolved through the module's imports, and its methods."""

    bases: list[str]
    methods: set[str]


def classes(rel: str, tree: ast.Module) -> dict[str, list[Klass]]:
    """name -> class statements of a module; a base is "module.Name" when imported or built in."""
    imported: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                imported[a.asname or top] = a.name if a.asname else top
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                imported[a.asname or a.name] = f"{node.module}.{a.name}"
    out: dict[str, list[Klass]] = defaultdict(list)
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = []
        for b in node.bases:
            text = ast.unparse(b.value if isinstance(b, ast.Subscript) else b)
            head, _, tail = text.partition(".")
            if head in imported:
                text = imported[head] + (f".{tail}" if tail else "")
            elif hasattr(builtins, head):
                text = f"builtins.{text}"
            bases.append(text)
        methods = {
            f.name for f in node.body if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        out[node.name].append(Klass(bases, methods))
    return out


def stdlib_member(dotted: str, name: str) -> bool | None:
    """Whether the standard-library class `dotted` has `name`; None when it cannot be told."""
    parts = dotted.split(".")
    if parts[0] not in sys.stdlib_module_names and parts[0] != "builtins":
        return None
    try:
        obj: Any = importlib.import_module(parts[0])
        for i, part in enumerate(parts[1:], start=2):
            if not hasattr(obj, part):
                importlib.import_module(".".join(parts[:i]))
            obj = getattr(obj, part)
    except (ImportError, AttributeError):
        return None
    return hasattr(obj, name) if isinstance(obj, type) else None


def external_protocol(cls: str, name: str, table: dict[str, list[Klass]]) -> str | None:
    """Why code outside the repository may call method `name` of class `cls` by protocol."""
    todo, seen = [cls], set()
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        for k in table.get(current, []):
            if "__getattr__" in k.methods:
                return "method of a proxy class (__getattr__): it speaks another object's protocol"
            for base in k.bases:
                short = base.split(".")[-1]
                if short == "object":
                    continue
                member = stdlib_member(base, name)
                if member is None and short in table:  # a class of this repository
                    todo.append(short)
                    continue
                if member:
                    return f"overrides {base}.{name}"
                if member is None:
                    return f"base {base} is external and unknown: may be an override"
    return None


def is_referenced(d: Def, refs: Refs) -> bool:
    """A mention of the name anywhere outside the function's own body."""
    return any(p != d.path or not d.first <= n <= d.end for p, n in refs.code.get(d.name, ()))


def owner_class(d: Def) -> str | None:
    """The class a method is defined in."""
    return d.qualname.split(".")[-2] if d.in_class else None


def label(
    d: Def,
    refs: Refs,
    executed: set[int],
    hooks: set[tuple[str, int]],
    table: dict[str, list[Klass]],
) -> tuple[str, str]:
    """('alive' | 'dead' | 'ambiguous', why). Evidence of life beats every other rule."""
    if executed & set(d.body):
        return "alive", "executed by the test suite"
    if (d.path, d.line) in hooks:
        return "alive", "overrides an external base-class method (framework hook)"
    if is_referenced(d, refs):
        return "alive", "referenced"
    if (cls := owner_class(d)) and (why := external_protocol(cls, d.name, table)):
        return "ambiguous", why
    if any(d.name.startswith(p) for p in refs.prefixes):
        return "ambiguous", "matches a dynamically built name"
    if any(x.split(".")[-1] not in _IGNORABLE for x in d.decorators):
        return "ambiguous", "registered by a decorator"
    if not is_private(d) or d.name in refs.exported:
        return "ambiguous", "public API, never executed"
    if not d.body:
        return "ambiguous", "one-line body: coverage cannot tell"
    return "dead", "never executed, never referenced, private"


# Runs inside the repo's own venv: which methods does an external base class call by name?
_HOOKS = """
import importlib, inspect, json, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
files = {p.resolve(): p for p in root.rglob("*.py")}
own = {p.stem for p in (root / "src").iterdir()} | {p.name for p in (root / "src").iterdir()}
out, unimported = [], []
for p in sorted((root / "src").rglob("*.py")):
    mod = ".".join(p.relative_to(root / "src").with_suffix("").parts).removesuffix(".__init__")
    if mod.endswith("__main__"):
        continue
    try:
        m = importlib.import_module(mod)
    except BaseException:  # e.g. Windows-only: its hooks cannot be listed
        unimported.append(p.relative_to(root).as_posix())
        continue
    for _, cls in inspect.getmembers(m, inspect.isclass):
        if cls.__module__ != mod:
            continue
        external = [b for b in cls.__mro__[1:]
                    if b is not object and b.__module__.split(".")[0] not in own]
        for name, value in vars(cls).items():
            fn = getattr(value, "__func__", getattr(value, "fget", value))
            code = getattr(inspect.unwrap(fn) if callable(fn) else fn, "__code__", None)
            if code and any(name in vars(b) for b in external):
                out.append([p.relative_to(root).as_posix(), name, code.co_firstlineno])
print(json.dumps([out, unimported]))
"""


def coverage_and_hooks(
    name: str, repo: Path, work: Path
) -> tuple[dict[str, set[int]], set[tuple[str, str, int]], set[str], str]:
    """Run the repo's test suite under coverage in its own venv (cached in `work`)."""
    venv, report = work / "venv" / name, work / "cov" / f"{name}.json"
    py = venv / "bin" / "python"
    if not report.exists():
        report.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["uv", "venv", "-q", "--clear", "-p", "3.12", str(venv)], check=True)
        install = ["uv", "pip", "install", "-q", "-p", str(py), "-e", str(repo), COVERAGE]
        subprocess.run([*install, *TEST_DEPS[name]], check=True)
        rc = report.with_suffix(".rc")
        data = report.with_suffix(".data")
        rc.write_text(
            f"[run]\nsource = {repo}/src\npatch = subprocess\nparallel = true\ndata_file = {data}\n"
        )
        env = {"PATH": f"{venv}/bin:/usr/bin:/bin", "HOME": str(work), "LANG": "C.UTF-8"}
        cov = [str(py), "-m", "coverage"]
        run = subprocess.run(
            [*cov, "run", f"--rcfile={rc}", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=repo, env=env, capture_output=True, text=True, timeout=1200,
        )  # fmt: skip
        report.with_suffix(".log").write_text(run.stdout + run.stderr)
        subprocess.run([*cov, "combine", f"--rcfile={rc}"], cwd=repo, env=env, check=True)
        subprocess.run(
            [*cov, "json", f"--rcfile={rc}", "-o", str(report)], cwd=repo, env=env, check=True
        )
    out = subprocess.run(
        [str(py), "-I", "-c", _HOOKS, str(repo)], check=True, capture_output=True, text=True
    ).stdout
    found, unimported = json.loads(out.splitlines()[-1])
    hooks = {(p, n, line) for p, n, line in found}
    executed = {}
    for path, data_ in json.loads(report.read_text())["files"].items():
        full = Path(path) if Path(path).is_absolute() else repo / path
        executed[full.resolve().relative_to(repo.resolve()).as_posix()] = set(
            data_["executed_lines"]
        )
    log = report.with_suffix(".log")
    text = log.read_text() if log.exists() else ""
    summary = next((x for x in reversed(text.splitlines()) if re.search(r"\d+ passed", x)), "")
    return executed, hooks, set(unimported), summary.strip("= ")


def axiom_dead(root: Path) -> tuple[dict[tuple[str, str], list[tuple[int, str]]], list[str]]:
    """What the product reports: (file, name) -> [(line, band)], and the dead files."""
    from axiom.cli import load_project
    from axiom.services import insights

    functions, graph = load_project(root)
    dead = insights.dead_code(graph, functions, root=str(root))
    flagged: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)
    for d in dead:
        flagged[(d["file_path"], d["name"])].append((d["line"], d["confidence"]))
    files = [
        f["file_path"] for f in insights.dead_files(graph, functions, dead, root=str(root))
    ]  # fmt: skip
    return flagged, files


def band_of(d: Def, flagged: dict[tuple[str, str], list[tuple[int, str]]]) -> str | None:
    """The confidence AXIOM gave this definition, or None."""
    return next(
        (b for line, b in flagged.get((d.path, d.name), ()) if d.first <= line <= d.line + 1), None
    )


def _is_dead(row: dict[str, Any]) -> bool:
    return bool(row["label"] == "dead")


def _banded(bands: tuple[str, ...]) -> Callable[[dict[str, Any]], bool]:
    return lambda row: row["band"] in bands


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per band precision (ambiguous excluded, and counted as wrong) and cumulative recall."""
    truly = [r for r in rows if r["label"] == "dead"]
    out: dict[str, Any] = {}
    for i, band in enumerate(BANDS):
        mine = [r for r in rows if r["band"] == band]
        decided = [r for r in mine if r["label"] != "ambiguous"]
        out[band] = {
            "flagged": len(mine),
            "ambiguous": len(mine) - len(decided),
            "precision": clustered(decided, _is_dead),
            "precision_strict": clustered(mine, _is_dead),
            "recall_up_to": clustered(truly, _banded(BANDS[: i + 1])),
        }
    flagged = [r for r in rows if r["band"]]
    out["all"] = {
        "flagged": len(flagged),
        "precision": clustered([r for r in flagged if r["label"] != "ambiguous"], _is_dead),
        "recall": clustered(truly, lambda r: r["band"] is not None),
    }
    return out


def snapshot_rows(name: str, work: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Label every function of one pinned repo."""
    pin = PINNED.get(name) or HISTORY[name]
    repo = snapshot(name, work / "snap" / name, pin=pin)
    from axiom.services import insights

    flagged, dead_files = axiom_dead(repo)  # before the test run adds build output
    library = insights.is_library(str(repo))
    executed, hooks, unimported, tests = coverage_and_hooks(name, repo, work)
    defs, refs, table = scan(repo)
    rows = []
    for d in defs:
        if d.name.startswith("__") and d.name.endswith("__"):
            continue
        hooked = {
            (p, d.line) for p, n, line in hooks if (p, n) == (d.path, d.name)
            and d.first <= line <= d.line
        }  # fmt: skip
        truth, why = label(d, refs, executed.get(d.path, set()), hooked, table)
        if truth == "dead" and d.in_class and d.path in unimported:
            truth, why = "ambiguous", "method in a module this platform cannot import"
        rows.append(
            {"repo": name, "function": f"{d.path}:{d.qualname}", "line": d.line,
             "label": truth, "why": why, "band": band_of(d, flagged)}
        )  # fmt: skip
    ran = {f: bool(executed.get(f)) for f in dead_files}
    return rows, {"tests": tests, "dead_files": ran, "commit": pin[1], "library": library}


def is_private(d: Def) -> bool:
    """Not part of any public API: removing it needs no deprecation. A public method of a private
    class does not qualify: public subclasses and returned instances expose it."""
    return d.name.startswith("_") or d.nested


def removed_as_unused(repo: Path, head: str, limit: int) -> list[tuple[str, str, list[Def]]]:
    """(commit, subject, deleted definitions) up to `head`: every deletion by a commit whose
    message claims to drop unused code, plus the private functions any other commit deleted."""
    common = ["log", head, "--no-merges", "--format=%H%x09%s", "--diff-filter=M"]
    said = git(*common, "-i", "-E", f"--grep={_REMOVAL}", f"-n{limit}", "--", "*.py", cwd=repo)
    private = git(*common, r"-G^\s*(async )?def _[a-z]", f"-n{limit * 3}", "--", "*.py", cwd=repo)
    claimed = set(said.splitlines())
    out = []
    for row in dict.fromkeys(said.splitlines() + private.splitlines()):
        sha, _, subject = row.partition("\t")
        gone: list[Def] = []
        changed = git("diff", "--name-only", "--diff-filter=M", f"{sha}^", sha, cwd=repo)
        for rel in changed.splitlines():
            if not rel.endswith(".py") or not is_product(rel):
                continue
            try:
                before = ast.parse(git("show", f"{sha}^:{rel}", cwd=repo))
                after = ast.parse(git("show", f"{sha}:{rel}", cwd=repo))
            except (SyntaxError, subprocess.CalledProcessError, UnicodeDecodeError):
                continue
            kept = {d.name for d in definitions(rel, after)}
            gone += [
                d
                for d in definitions(rel, before)
                if d.name not in kept
                and (row in claimed or is_private(d))
                and not (d.name.startswith("__") and d.name.endswith("__"))
                and not any(x.split(".")[-1] == "overload" for x in d.decorators)
            ]
        if gone:
            out.append((sha, subject, gone))
    return out


def history_rows(name: str, work: Path, limit: int) -> list[dict[str, Any]]:
    """Deleted functions of one repo, tagged with the truth set(s) each belongs to.

    `unreferenced`: nothing at the parent mentions it (the signal AXIOM itself uses, so recall on
    it says nothing about functions that are still mentioned). `declared`: the commit message
    says it removes unused or dead code; no reference filter at all.
    """
    url, head = HISTORY[name]
    repo = work / "history" / name
    if not repo.exists():
        repo.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", url, str(repo), cwd=repo.parent)
    rows: list[dict[str, Any]] = []
    for sha, subject, gone in removed_as_unused(repo, head, limit):
        declared = declares_removal(subject)
        if declared:  # a function that only moved to another file was not removed
            git("checkout", "-q", "--detach", "--force", sha, cwd=repo)
            kept = {d.name for d in scan(repo)[0]}
        git("checkout", "-q", "--detach", "--force", f"{sha}^", cwd=repo)
        _, refs, table = scan(repo)
        cases = []
        for d in gone:
            cls = owner_class(d)
            dispatched = any(d.name.startswith(p) for p in refs.prefixes)
            if dispatched or (cls and external_protocol(cls, d.name, table)):
                continue  # may be alive by protocol or getattr dispatch: not ground truth
            sets = []
            if not is_referenced(d, refs):
                sets.append("unreferenced")
            if declared and d.name not in kept:
                sets.append("declared")
            if sets:
                cases.append((d, sets))
        if not cases:
            continue
        flagged, _ = axiom_dead(repo)
        for d, sets in cases:
            rows.append(
                {"repo": name, "function": f"{d.path}:{d.qualname}", "commit": sha[:10],
                 "subject": subject, "sets": sets, "private": is_private(d),
                 "band": band_of(d, flagged)}
            )  # fmt: skip
    git("checkout", "-q", "--detach", "--force", head, cwd=repo)
    return rows


def history_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Recall per truth set, by visibility and held-out status."""

    def recall(sub: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "any": clustered(sub, lambda r: r["band"] is not None),
            "high_medium": clustered(sub, lambda r: r["band"] in BANDS[:2]),
        }

    out: dict[str, Any] = {}
    for name in ("unreferenced", "declared"):
        mine = [r for r in rows if name in r["sets"]]
        out[name] = {
            "all": recall(mine),
            "private": recall([r for r in mine if r["private"]]),
            "held_out": recall([r for r in mine if r["repo"] in HELD_OUT]),
            "bands": dict(Counter(str(r["band"]) for r in mine)),
        }
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--commits", type=int, default=80, help="message-matched commits per repo")
    ap.add_argument("--out", type=Path, default=ROOT / "eval" / "dead_code" / "results.json")
    ap.add_argument("--split", choices=list(SNAPSHOTS), default="dev")
    a = ap.parse_args(argv)
    names = HELD_OUT if a.split == "held_out" else tuple(n for n in HISTORY if n not in HELD_OUT)
    work = a.work.resolve()
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    for name in SNAPSHOTS[a.split]:
        got, meta[name] = snapshot_rows(name, work)
        rows += got
        print(name, meta[name]["tests"], flush=True)
    past: list[dict[str, Any]] = []
    for name in names:
        past += history_rows(name, work, a.commits)
        print(f"history {name}: {sum(r['repo'] == name for r in past)} removals", flush=True)
    write_result(
        a.out,
        {
            "held_out": list(HELD_OUT),
            "preregistered": {n: HISTORY[n][1] for n in HELD_OUT},
            "split": a.split,
            "history_heads": {n: HISTORY[n][1] for n in names},
            "test_deps": TEST_DEPS | {"coverage": COVERAGE},
            "repos": meta,
            "snapshot": summarise(rows),
            "labels": dict(Counter(r["label"] for r in rows)),
            "history": history_summary(past),
            # every flagged or truly dead function, so each verdict can be checked by hand
            "cases": [r for r in rows if r["band"] or r["label"] == "dead"],
            "history_cases": past,
        },
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
