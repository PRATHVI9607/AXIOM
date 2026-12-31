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
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]

from evalcommon import PINNED, ROOT, git, proportion, snapshot, write_result  # noqa: E402

HISTORY = {
    "click": "https://github.com/pallets/click",
    "requests": "https://github.com/psf/requests",
    "flask": "https://github.com/pallets/flask",
    # Not in the eval corpus and never used to tune AXIOM: held out.
    "jinja": "https://github.com/pallets/jinja",
    "werkzeug": "https://github.com/pallets/werkzeug",
    "httpx": "https://github.com/encode/httpx",
}
HELD_OUT = ("flask", "jinja", "werkzeug", "httpx")
TEST_DEPS = {
    "click": ["pytest", "pytest-timeout"],
    "requests": ["pytest", "pytest-httpbin==2.1.0", "pytest-mock", "trustme", "PySocks", "chardet"],
    "flask": ["pytest", "asgiref", "python-dotenv"],
}
BANDS = ("high", "medium", "low")
_REMOVAL = r"(remov|delet|drop|clean).{0,40}(unused|dead|obsolete|leftover|unnecessary)|unused"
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
    documented: set[str] = field(default_factory=set)
    prefixes: set[str] = field(default_factory=set)  # getattr(self, f"visit_{kind}")


def is_test_path(rel: str) -> bool:
    """Test code is outside the dead-code question."""
    parts = rel.split("/")
    return any(p in ("tests", "test", "testing_utils") for p in parts[:-1]) or parts[-1].startswith(
        ("test_", "conftest")
    )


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


def scan(root: Path) -> tuple[list[Def], Refs]:
    """All non-test definitions, and references from every file (tests count as references)."""
    defs: list[Def] = []
    refs = Refs()
    for path in files_under(root, ".py"):
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, ValueError):
            continue
        add_references(refs, rel, tree)
        if not is_test_path(rel) and not rel.startswith(("docs/", "examples/")):
            defs += definitions(rel, tree)
    for path in files_under(root, ".toml", ".cfg", ".ini"):
        for target in re.findall(r"[\w.]+:([A-Za-z_]\w*)", path.read_text(errors="replace")):
            refs.code[target].append((path.name, 0))  # entry points
    for path in files_under(root, ".rst", ".md", ".txt"):
        refs.documented.update(re.findall(r"[A-Za-z_]\w*", path.read_text(errors="replace")))
    return defs, refs


def is_referenced(d: Def, refs: Refs) -> bool:
    """A mention of the name anywhere outside the function's own body."""
    return any(p != d.path or not d.first <= n <= d.end for p, n in refs.code.get(d.name, ()))


def label(d: Def, refs: Refs, executed: set[int], hooks: set[tuple[str, int]]) -> tuple[str, str]:
    """('alive' | 'dead' | 'ambiguous', why). Evidence of life beats every other rule."""
    if executed & set(d.body):
        return "alive", "executed by the test suite"
    if (d.path, d.line) in hooks:
        return "alive", "overrides an external base-class method (framework hook)"
    if is_referenced(d, refs):
        return "alive", "referenced"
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
        subprocess.run(["uv", "venv", "-q", "-p", "3.12", str(venv)], check=True)
        install = ["uv", "pip", "install", "-q", "-p", str(py), "-e", str(repo), "coverage>=7.10"]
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


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Per band precision (ambiguous excluded, and counted as wrong) and cumulative recall."""
    truly = [r for r in rows if r["label"] == "dead"]
    out: dict[str, Any] = {}
    for i, band in enumerate(BANDS):
        mine = [r for r in rows if r["band"] == band]
        right = sum(r["label"] == "dead" for r in mine)
        decided = sum(r["label"] != "ambiguous" for r in mine)
        out[band] = {
            "flagged": len(mine),
            "ambiguous": len(mine) - decided,
            "precision": proportion(right, decided),
            "precision_strict": proportion(right, len(mine)),
            "recall_up_to": proportion(sum(r["band"] in BANDS[: i + 1] for r in truly), len(truly)),
        }
    hit = sum(r["band"] is not None and r["label"] == "dead" for r in rows)
    decided = sum(r["band"] is not None and r["label"] != "ambiguous" for r in rows)
    out["all"] = {
        "flagged": sum(r["band"] is not None for r in rows),
        "precision": proportion(hit, decided),
        "recall": proportion(hit, len(truly)),
    }
    return out


def snapshot_rows(name: str, work: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Label every function of one pinned repo."""
    repo = snapshot(name, work / "snap" / name)
    flagged, dead_files = axiom_dead(repo)  # before the test run adds build output
    executed, hooks, unimported, tests = coverage_and_hooks(name, repo, work)
    defs, refs = scan(repo)
    rows = []
    for d in defs:
        if d.name.startswith("__") and d.name.endswith("__"):
            continue
        hooked = {
            (p, d.line) for p, n, line in hooks if (p, n) == (d.path, d.name)
            and d.first <= line <= d.line
        }  # fmt: skip
        truth, why = label(d, refs, executed.get(d.path, set()), hooked)
        if truth == "dead" and d.in_class and d.path in unimported:
            truth, why = "ambiguous", "method in a module this platform cannot import"
        rows.append(
            {"repo": name, "function": f"{d.path}:{d.qualname}", "line": d.line,
             "label": truth, "why": why, "band": band_of(d, flagged)}
        )  # fmt: skip
    ran = {f: bool(executed.get(f)) for f in dead_files}
    return rows, {"tests": tests, "dead_files": ran, "commit": PINNED[name][1]}


def is_private(d: Def) -> bool:
    """Not part of any public API: removing it needs no deprecation. A public method of a private
    class does not qualify: public subclasses and returned instances expose it."""
    return d.name.startswith("_") or d.nested


def removed_as_unused(repo: Path, limit: int) -> list[tuple[str, str, list[Def]]]:
    """(commit, subject, deleted definitions): every deletion by a commit claiming to drop unused
    code, plus the private functions any other commit deleted."""
    common = ["log", "--no-merges", "--format=%H%x09%s", "--diff-filter=M"]
    said = git(*common, "-i", "-E", f"--grep={_REMOVAL}", f"-n{limit}", "--", "*.py", cwd=repo)
    private = git(*common, r"-G^\s*(async )?def _[a-z]", f"-n{limit * 3}", "--", "*.py", cwd=repo)
    claimed = set(said.splitlines())
    out = []
    for row in dict.fromkeys(said.splitlines() + private.splitlines()):
        sha, _, subject = row.partition("\t")
        gone: list[Def] = []
        changed = git("diff", "--name-only", "--diff-filter=M", f"{sha}^", sha, cwd=repo)
        for rel in changed.splitlines():
            if not rel.endswith(".py") or is_test_path(rel):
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
                and not any(x.split(".")[-1] == "overload" for x in d.decorators)
            ]
        if gone:
            out.append((sha, subject, gone))
    return out


def history_rows(name: str, work: Path, limit: int) -> list[dict[str, Any]]:
    """Recall on real history: deleted functions that nothing referenced at the parent commit."""
    repo = work / "history" / name
    if not repo.exists():
        repo.parent.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", HISTORY[name], str(repo), cwd=repo.parent)
    head = git("rev-parse", "HEAD", cwd=repo)
    rows: list[dict[str, Any]] = []
    for sha, subject, gone in removed_as_unused(repo, limit):
        git("checkout", "-q", "--detach", "--force", f"{sha}^", cwd=repo)
        _, refs = scan(repo)
        dead = [
            d for d in gone
            if not (d.name.startswith("__") and d.name.endswith("__"))
            and not is_referenced(d, refs)
            and not any(d.name.startswith(p) for p in refs.prefixes)
        ]  # fmt: skip
        if not dead:
            continue
        flagged, _ = axiom_dead(repo)
        for d in dead:
            private = is_private(d)
            rows.append(
                {"repo": name, "function": f"{d.path}:{d.qualname}", "commit": sha[:10],
                 "subject": subject, "private": private, "band": band_of(d, flagged),
                 "decorators": d.decorators, "method": d.in_class}
            )  # fmt: skip
    git("checkout", "-q", "--detach", "--force", head, cwd=repo)
    return rows


def history_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Recall by visibility and by held-out status."""

    def recall(sub: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "any": proportion(sum(r["band"] is not None for r in sub), len(sub)),
            "high_medium": proportion(sum(r["band"] in BANDS[:2] for r in sub), len(sub)),
        }

    return {
        "all": recall(rows),
        "private": recall([r for r in rows if r["private"]]),
        "held_out": recall([r for r in rows if r["repo"] in HELD_OUT]),
        "bands": dict(Counter(str(r["band"]) for r in rows)),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--commits", type=int, default=80, help="message-matched commits per repo")
    ap.add_argument("--out", type=Path, default=ROOT / "eval" / "dead_code" / "results.json")
    a = ap.parse_args(argv)
    work = a.work.resolve()
    rows: list[dict[str, Any]] = []
    meta: dict[str, Any] = {}
    for name in PINNED:
        got, meta[name] = snapshot_rows(name, work)
        rows += got
        print(name, meta[name]["tests"], flush=True)
    past: list[dict[str, Any]] = []
    for name in HISTORY:
        past += history_rows(name, work, a.commits)
        print(f"history {name}: {sum(r['repo'] == name for r in past)} dead deletions", flush=True)
    write_result(
        a.out,
        {
            "held_out": list(HELD_OUT),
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
