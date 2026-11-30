"""AXIOM command-line entry point (installed as `axiom`).

axiom serve [--host H] [--port P]   migrate the DB, then start the backend
axiom migrate                       apply database migrations and exit
axiom check [PATH] [--base REF]     offline risk gate for CI / pre-commit (no server, no DB)
axiom analyze PATH                  like check, but never fails the build
axiom version
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import logging
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from axiom import __version__

logger = logging.getLogger("axiom.cli")

EXIT_OK, EXIT_GATE, EXIT_ERROR = 0, 1, 2


# --------------------------------------------------------------------------- migrations
def run_migrations() -> None:
    """Upgrade the database to head using the migrations packaged inside `axiom/`.

    Raises RuntimeError with an actionable message on failure — there is deliberately no
    create_all fallback, so a broken schema never goes unnoticed.
    """
    from alembic import command
    from alembic.config import Config

    from axiom.core.config import get_settings

    script_dir = Path(__file__).resolve().parent / "migrations"
    if not (script_dir / "env.py").exists():
        raise RuntimeError(f"Migration scripts not found at {script_dir}; broken installation.")
    cfg = Config()
    cfg.set_main_option("script_location", str(script_dir))
    cfg.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))
    try:
        command.upgrade(cfg, "head")
    except Exception as exc:  # alembic/SQLAlchemy/driver errors are all fatal here
        raise RuntimeError(
            f"Database migration failed: {exc}\n"
            "Check DATABASE_URL and that the database is reachable, then retry `axiom migrate`."
        ) from exc


def cmd_migrate(_args: argparse.Namespace) -> int:
    """Apply database migrations."""
    try:
        run_migrations()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print("Database is up to date.")
    return EXIT_OK


def cmd_serve(args: argparse.Namespace) -> int:
    """Validate configuration, migrate, and start the FastAPI backend with uvicorn."""
    import uvicorn

    from axiom.core.config import get_settings
    from axiom.core.security import validate_startup

    settings = get_settings()
    host = args.host or settings.host
    port = args.port or settings.port
    try:
        validate_startup(settings, host)
        run_migrations()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    print(f"AXIOM {__version__} serving on http://{host}:{port}  (docs at /docs)")
    uvicorn.run(
        "axiom.main:app",
        host=host,
        port=port,
        log_level=args.log_level,
        reload=args.reload,
    )
    return EXIT_OK


# --------------------------------------------------------------------------- check
@dataclass
class Finding:
    """One risky function in scope, with its signals, blast radius and patch candidates."""

    function_id: str
    name: str
    file: str  # repo-relative, posix
    line: int
    end_line: int
    risk: float
    signals: list[str] = field(default_factory=list)
    blast_count: int = 0
    blast_top: list[str] = field(default_factory=list)
    patches: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "function": self.name,
            "file": self.file,
            "line": self.line,
            "end_line": self.end_line,
            "risk": round(self.risk, 4),
            "signals": self.signals,
            "blast_radius": self.blast_count,
            "blast_top": self.blast_top,
            "patches": self.patches,
        }


def _git(root: Path, *args: str) -> str:
    """Run a git command in `root`, raising RuntimeError with its stderr on failure."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise RuntimeError(f"git is not available: {exc}") from exc
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _changed_files(root: Path, base: str) -> tuple[set[Path], Path]:
    """Files added/changed/modified/renamed vs `base` (merge-base diff), plus the repo toplevel."""
    top = Path(_git(root, "rev-parse", "--show-toplevel"))
    try:
        # --end-of-options: a hostile base like "--output=/x" must never be parsed as a flag.
        _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base}^{{commit}}")
        out = _git(
            root, "diff", "--name-only", "--diff-filter=ACMR", "--end-of-options", f"{base}...HEAD"
        )
    except RuntimeError as exc:
        raise RuntimeError(
            f"{exc}\nIs '{base}' fetched? In CI use `fetch-depth: 0` on actions/checkout."
        ) from exc
    return {(top / line).resolve() for line in out.splitlines() if line.strip()}, top


def _signals(features: dict[str, Any]) -> list[str]:
    raw = features.get("signals") or []
    if isinstance(raw, dict):
        raw = [k for k, v in raw.items() if v]
    return [str(s) for s in raw]


_TEST_DIRS = {"tests", "test", "__tests__", "fixtures", "testdata", "spec"}
_TEST_FILE_GLOBS = (
    "test_*.py", "*_test.py", "*_test.go", "*.test.js", "*.test.jsx", "*.test.ts",
    "*.test.tsx", "*.spec.js", "*.spec.jsx", "*.spec.ts", "*.spec.tsx", "*Test.java",
    "*Tests.java", "conftest.py",
)  # fmt: skip


_NONPROD_DIRS = {
    "examples", "example", "docs", "doc", "demo", "demos", "samples", "sample",
    "benchmarks", "bench",
}  # fmt: skip


def is_nonprod_path(rel: str) -> bool:
    """True for examples/docs/demo/benchmark code (never shipped), on a root-relative posix path."""
    return any(d in _NONPROD_DIRS for d in rel.split("/")[:-1])


def is_test_path(rel: str) -> bool:
    """True for test/fixture code, judged on the posix path relative to the project root."""
    parts = rel.split("/")
    if any(d in _TEST_DIRS for d in parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(parts[-1], g) for g in _TEST_FILE_GLOBS)


def load_ignore_globs(root: Path, base: str | None = None) -> list[str]:
    """Globs from `.axiomignore` (one per line, `#` comments, blanks skipped).

    With `base`, the file is read from that commit, never the working tree: a PR must not be
    able to exempt itself from the gate by editing .axiomignore.
    """
    try:
        if base:
            text = _git(root, "show", "--end-of-options", f"{base}:./.axiomignore")
        else:
            text = (root / ".axiomignore").read_text(encoding="utf-8")
    except (OSError, RuntimeError):
        return []
    return [
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]


def is_excluded(rel: str, include_tests: bool, globs: list[str]) -> bool:
    """Excluded as test/example code (unless opted in) or by any --exclude/.axiomignore glob."""
    if not include_tests and (is_test_path(rel) or is_nonprod_path(rel)):
        return True
    return any(fnmatch.fnmatch(rel, g) for g in globs)


def run_check(
    root: Path,
    base: str | None,
    top_n: int,
    include_tests: bool = False,
    exclude: list[str] | None = None,
) -> tuple[list[Finding], dict[str, Any], Path]:
    """Parse the repo, build the graph, and score the in-scope functions. Returns
    (findings sorted by risk desc, summary, path-base used for relative paths)."""
    from axiom.services.ast_service import collect_source_files, detect_language, get_parser
    from axiom.services.gnn_service import get_gnn
    from axiom.services.patch_service import PATTERN_SEVERITY, PatchGenerator
    from axiom.services.predict_service import get_predictor

    rel_base = root
    scope: set[Path] | None = None
    if base:
        scope, rel_base = _changed_files(root, base)

    parser = get_parser()
    functions = []
    cli_globs = exclude or []
    ignore_globs = load_ignore_globs(root, base)
    files: list[str] = []
    excluded: list[str] = []
    ignored_count = 0
    for path in collect_source_files(str(root)):
        resolved = Path(path).resolve()
        if not resolved.is_relative_to(root):  # symlink pointing outside the project
            logger.warning("skipping %s: resolves outside %s", path, root)
            continue
        rel_path = resolved.relative_to(root).as_posix()
        if is_excluded(rel_path, include_tests, cli_globs):
            excluded.append(path)
        elif any(fnmatch.fnmatch(rel_path, g) for g in ignore_globs):
            ignored_count += 1
        else:
            files.append(path)
    excluded_changed_functions = 0
    for path in excluded:
        if scope is not None and Path(path).resolve() in scope:
            try:
                excluded_changed_functions += len(parser.parse_file(path))
            except Exception as exc:  # counting only; never fatal
                logger.warning("skipping %s: %s", path, exc)
    for path in files:
        try:
            functions.extend(parser.parse_file(path))
        except Exception as exc:  # one unparsable file must not abort the run
            logger.warning("skipping %s: %s", path, exc)
    graph = get_gnn().build_graph(functions)
    predictor = get_predictor()
    patcher = PatchGenerator()

    def rel(p: str) -> str:
        try:
            return Path(p).resolve().relative_to(rel_base.resolve()).as_posix()
        except ValueError:
            return Path(p).as_posix()

    in_scope = [
        n for n in graph.nodes.values() if scope is None or Path(n.file_path).resolve() in scope
    ]
    in_scope.sort(key=lambda n: n.risk_score, reverse=True)

    # Patch detection per in-scope file (text only; one pass per file).
    patches_by_file: dict[str, list[Any]] = {}
    scan = [f for f in files if scope is None or Path(f).resolve() in scope]
    for fp in sorted(scan):
        lang = detect_language(fp) or "python"
        try:
            code = Path(fp).read_text(encoding="utf-8", errors="replace")
            patches_by_file[fp] = patcher.generate(code, file_path=fp, language=lang)
        except (OSError, ValueError) as exc:
            logger.warning("patch scan skipped for %s: %s", fp, exc)

    findings: list[Finding] = []
    for i, n in enumerate(in_scope):
        cands = [
            c
            for c in patches_by_file.get(n.file_path, [])
            if n.start_line <= getattr(c, "line", 0) <= n.end_line
        ]
        f = Finding(
            function_id=n.id,
            name=n.label,
            file=rel(n.file_path),
            line=n.start_line,
            end_line=n.end_line,
            risk=n.risk_score,
            signals=_signals(n.features),
            patches=[
                {
                    "pattern": c.pattern,
                    "line": c.line,
                    "description": getattr(c, "description", ""),
                    "verified": bool(c.verified),
                    "confidence": c.confidence,
                }
                for c in cands
            ],
        )
        if i < top_n or cands:  # blast radius only where it will be shown
            try:
                radius = predictor.predict_blast_radius(graph, n.id, top_k=50)
            except KeyError:
                radius = []
            f.blast_count = len(radius)
            f.blast_top = [r["function_name"] for r in radius[:3]]
        findings.append(f)

    # Module-level findings: patch hits outside every function (e.g. a hardcoded API key).
    # shortcut: with --base the whole changed file counts, not just the changed hunks.
    spans: dict[str, list[tuple[int, int]]] = {}
    for n in graph.nodes.values():
        spans.setdefault(n.file_path, []).append((n.start_line, n.end_line))
    for fp, cands in patches_by_file.items():
        for c in cands:
            line = int(getattr(c, "line", 0) or 0)
            if any(s <= line <= e for s, e in spans.get(fp, [])):
                continue
            sev = PATTERN_SEVERITY.get(c.pattern, 0.5)
            findings.append(
                Finding(
                    function_id=f"module:{fp}:{line}",
                    name="<module>",
                    file=rel(fp),
                    line=line,
                    end_line=line,
                    risk=sev,
                    signals=[c.pattern],
                    patches=[
                        {
                            "pattern": c.pattern,
                            "line": line,
                            "description": getattr(c, "description", ""),
                            "verified": bool(c.verified),
                            "confidence": c.confidence,
                        }
                    ],
                )
            )
    findings.sort(key=lambda f: f.risk, reverse=True)

    summary = {
        "version": __version__,
        "root": str(root),
        "base": base,
        "excluded_files": len(excluded),
        "ignored_by_axiomignore": ignored_count,
        "excluded_changed_functions": excluded_changed_functions,
        "files_scanned": len(files),
        "functions": len(graph.nodes),
        "functions_in_scope": len(in_scope),
        "health": get_gnn().codebase_health(graph),
    }
    return findings, summary, rel_base


def _sarif(findings: list[Finding], threshold: float) -> dict[str, Any]:
    """Render findings as SARIF 2.1.0 (GitHub code scanning compatible)."""
    rules: dict[str, dict[str, Any]] = {
        "AXIOM-RISK": {
            "id": "AXIOM-RISK",
            "name": "HighRiskFunction",
            "shortDescription": {"text": "Function risk score exceeds threshold"},
        }
    }
    results: list[dict[str, Any]] = []

    def loc(file: str, line: int) -> list[dict[str, Any]]:
        return [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": file},
                    "region": {"startLine": max(line, 1)},
                }
            }
        ]

    for f in findings:
        if f.risk >= threshold:
            sig = f" (signals: {', '.join(f.signals)})" if f.signals else ""
            results.append(
                {
                    "ruleId": "AXIOM-RISK",
                    "level": "warning",
                    "message": {
                        "text": f"{f.name}: risk {f.risk:.2f}, blast radius {f.blast_count}{sig}"
                    },
                    "locations": loc(f.file, f.line),
                }
            )
        for p in f.patches:
            rid = f"AXIOM-{str(p['pattern']).upper().replace('_', '-')}"
            rules.setdefault(
                rid, {"id": rid, "name": str(p["pattern"]), "shortDescription": {"text": rid}}
            )
            tag = "verified patch available" if p["verified"] else "patch candidate"
            results.append(
                {
                    "ruleId": rid,
                    "level": "error" if p["verified"] else "warning",
                    "message": {"text": f"{p['description'] or p['pattern']} ({tag})"},
                    "locations": loc(f.file, int(p["line"] or f.line)),
                }
            )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "AXIOM",
                        "version": __version__,
                        "informationUri": "https://github.com/PRATHVI9607/AXIOM",
                        "rules": list(rules.values()),
                    }
                },
                "results": results,
            }
        ],
    }


def _gh_escape(s: str) -> str:
    """Escape a workflow-command message."""
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_prop(s: str) -> str:
    """Escape a workflow-command property value (file=, line=, title=)."""
    return _gh_escape(s).replace(":", "%3A").replace(",", "%2C")


def _render_text(
    findings: list[Finding], summary: dict[str, Any], threshold: float, top: int
) -> str:
    n_patch = sum(len(f.patches) for f in findings)
    n_ver = sum(1 for f in findings for p in f.patches if p["verified"])
    over = sum(1 for f in findings if f.risk >= threshold)
    scope = f"changed vs {summary['base']}" if summary["base"] else "all files"
    lines = [
        f"AXIOM {summary['version']}: {summary['functions']} functions in "
        f"{summary['files_scanned']} files, health {summary['health']} ({scope}: "
        f"{summary['functions_in_scope']} functions"
        + (
            f", {summary['excluded_changed_functions']} excluded as tests/examples"
            if summary["base"]
            else ""
        )
        + (
            f", {summary['ignored_by_axiomignore']} ignored by .axiomignore"
            if summary["ignored_by_axiomignore"]
            else ""
        )
        + ")",
        f"{over} at/above risk {threshold}; {n_patch} patch candidates ({n_ver} verified)",
    ]
    for f in findings[:top]:
        mark = "!" if f.risk >= threshold else " "
        sig = f"  signals: {', '.join(f.signals)}" if f.signals else ""
        callers = f"  callers: {', '.join(f.blast_top)}" if f.blast_top else ""
        lines.append(
            f"{mark} {f.risk:.2f}  {f.name:30.30} {f.file}:{f.line}  "
            f"blast {f.blast_count}{sig}{callers}"
        )
        for p in f.patches:
            v = "verified" if p["verified"] else "unverified"
            lines.append(f"          patch: {p['pattern']} line {p['line']} ({v})")
    return "\n".join(lines)


def _check(args: argparse.Namespace, gate: bool) -> int:
    root = Path(args.path).resolve()
    if not root.exists():
        print(f"error: path does not exist: {root}", file=sys.stderr)
        return EXIT_ERROR
    try:
        findings, summary, _ = run_check(
            root,
            getattr(args, "base", None),
            args.top,
            getattr(args, "include_tests", False),
            getattr(args, "exclude", None),
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except Exception as exc:  # unexpected crash must not look like a gate failure (exit 1)
        logger.exception("axiom check crashed")
        print(f"error: unexpected failure: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR

    threshold = args.threshold
    over = [f for f in findings if f.risk >= threshold]
    new_vulns = [f for f in findings if any(p["verified"] for p in f.patches)]
    max_risk = max((f.risk for f in findings), default=0.0)
    failed = gate and (bool(over) or (getattr(args, "fail_on_new", False) and bool(new_vulns)))

    report = {
        **summary,
        "threshold": threshold,
        "max_risk": round(max_risk, 4),
        "findings": [f.to_dict() for f in findings if f.risk >= threshold or f.patches],
        "failed": failed,
    }
    fmt = args.format
    if fmt == "json":
        print(json.dumps(report, indent=2))
    elif fmt == "sarif":
        print(json.dumps(_sarif(findings, threshold), indent=2))
    elif fmt == "github":
        for f in findings:
            if f.risk >= threshold:
                msg = f"{f.name}: risk {f.risk:.2f}, blast radius {f.blast_count}"
                print(
                    f"::warning file={_gh_prop(f.file)},line={f.line},"
                    f"title=AXIOM risk::{_gh_escape(msg)}"
                )
            for p in f.patches:
                kind = "verified patch available" if p["verified"] else "patch candidate"
                msg = f"{p['description'] or p['pattern']} ({kind})"
                print(
                    f"::warning file={_gh_prop(f.file)},line={int(p['line'] or f.line)},"
                    f"title={_gh_prop('AXIOM ' + str(p['pattern']))}::{_gh_escape(msg)}"
                )
        print(_render_text(findings, summary, threshold, args.top))
    else:
        print(_render_text(findings, summary, threshold, args.top))

    if getattr(args, "sarif", ""):
        Path(args.sarif).write_text(json.dumps(_sarif(findings, threshold)), encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return EXIT_GATE if failed else EXIT_OK


def cmd_check(args: argparse.Namespace) -> int:
    """Offline risk gate: exit 1 if a changed function meets the risk threshold."""
    return _check(args, gate=True)


def cmd_analyze(args: argparse.Namespace) -> int:
    """Report risk for a whole project without gating (alias of `check --no-gate`)."""
    args.base, args.format, args.sarif = None, "text", ""
    return _check(args, gate=False)


# --------------------------------------------------------------------------- entry
def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="axiom", description="AXIOM code intelligence")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Validate config, migrate, start the backend")
    p_serve.add_argument("--host", default=None, help="default: AXIOM_HOST (127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=None, help="default: AXIOM_PORT (8000)")
    p_serve.add_argument("--log-level", default="info")
    p_serve.add_argument("--reload", action="store_true", help="Auto-reload (development)")
    p_serve.set_defaults(func=cmd_serve)

    p_mig = sub.add_parser("migrate", help="Apply database migrations")
    p_mig.set_defaults(func=cmd_migrate)

    p_chk = sub.add_parser("check", help="Offline risk gate (no server, no DB)")
    p_chk.add_argument("path", nargs="?", default=".", help="Project root (default: .)")
    p_chk.add_argument("--base", default=None, help="Only gate files changed vs this git ref")
    p_chk.add_argument("--threshold", type=float, default=0.7, help="Fail at risk >= this")
    p_chk.add_argument("--format", choices=["text", "json", "sarif", "github"], default="text")
    p_chk.add_argument("--fail-on-new", action="store_true", help="Also fail on verified patches")
    p_chk.add_argument("--sarif", default="", help="Also write SARIF 2.1.0 to this file")
    p_chk.add_argument("--json", default="", help="Also write the JSON report to this file")
    p_chk.add_argument(
        "--include-tests",
        action="store_true",
        help="Also analyze test, fixture and example/docs/demo/benchmark code",
    )
    p_chk.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                       help="Skip paths matching GLOB (relative to root; repeatable)")  # fmt: skip
    p_chk.add_argument("--top", type=int, default=10, help="Rows in the text report")
    p_chk.set_defaults(func=cmd_check)

    p_an = sub.add_parser("analyze", help="Analyze a project (never fails the build)")
    p_an.add_argument("path", help="Path to the project root")
    p_an.add_argument("--threshold", type=float, default=0.7)
    p_an.add_argument("--top", type=int, default=15, help="How many top-risk functions to print")
    p_an.add_argument("--json", default="", help="Also write the JSON report to this file")
    p_an.set_defaults(func=cmd_analyze)

    p_ver = sub.add_parser("version", help="Print version")
    p_ver.set_defaults(func=lambda _a: (print(f"AXIOM {__version__}"), 0)[1])

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
