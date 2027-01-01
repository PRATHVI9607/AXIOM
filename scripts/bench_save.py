# Save latency on a real checkout: a warm server, one-function edits, request to diagnostics.
"""Start `axiom serve` on a copy of a repository, then time `POST /analyze/save` after real
one-function edits in different files. Usage: python scripts/bench_save.py [repo] [--saves N]."""

from __future__ import annotations

import argparse
import ast
import json
import os
import random
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

# each edit is a change a developer makes: it parses, and most keep every declaration
EDITS = (
    "_audit = {n}",
    "if {n} < 0:\n    raise ValueError('negative')",
    "for _item in range({n}):\n    print(_item)",
    "return_code = len(str({n}))",
    "eval(str({n}))",
)


def call(base: str, path: str, body: dict[str, Any] | None = None, post: bool = False) -> Any:
    """One JSON request to the server."""
    data = json.dumps(body).encode() if body is not None else (b"" if post else None)
    request = urllib.request.Request(base + path, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)


def edit(path: Path, rng: random.Random) -> bool:
    """Insert one statement at the top of one function's body; False if the file has none."""
    source = path.read_text(errors="replace")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    found = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body[0].lineno > node.lineno
    ]
    if not found:
        return False
    body = rng.choice(found).body
    # after the docstring, so that it stays one
    first = body[1] if len(body) > 1 and isinstance(body[0], ast.Expr) else body[0]
    lines = source.split("\n")
    pad = " " * first.col_offset
    at = min([first.lineno, *(d.lineno for d in getattr(first, "decorator_list", []))]) - 1
    text = rng.choice(EDITS).format(n=rng.randrange(10_000))
    lines[at:at] = [pad + line for line in text.split("\n")]
    updated = "\n".join(lines)
    ast.parse(updated)
    path.write_text(updated)
    return True


def main() -> None:
    """Run the benchmark and print one JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    default = Path.home() / ".cache/axiom-eval/django"
    parser.add_argument("repo", nargs="?", type=Path, default=default)
    parser.add_argument("--saves", type=int, default=50)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--pause", type=float, nargs=2, default=(2.0, 10.0), metavar=("MIN", "MAX"))
    args = parser.parse_args()
    rng = random.Random(args.seed)
    with tempfile.TemporaryDirectory(prefix="axiom-bench-") as tmp:
        repo = Path(tmp) / "repo"
        shutil.copytree(args.repo, repo, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        env = {
            **os.environ,
            "DATABASE_URL": f"sqlite+aiosqlite:///{tmp}/axiom.db",
            "AXIOM_AUTH_REQUIRED": "false",
            "CHROMA_URL": "http://127.0.0.1:9",  # closed: the in-process store
            "AXIOM_EMBED_PROVIDER": "local",  # hash vectors: a model would only slow the scan
            "AXIOM_CACHE_DIR": f"{tmp}/cache",
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent),
        }
        command = [sys.executable, "-m", "axiom.cli", "serve", "--port", str(port)]
        log = open(Path(tmp) / "server.log", "w")  # noqa: SIM115 - the server outlives the block
        server = subprocess.Popen(command, cwd=tmp, env=env, stdout=log, stderr=log)
        try:
            print(json.dumps(run(f"http://127.0.0.1:{port}", repo, args, rng)))
        except BaseException:
            print((Path(tmp) / "server.log").read_text()[-4000:], file=sys.stderr)
            raise
        finally:
            server.terminate()
            server.wait(timeout=120)


def run(base: str, repo: Path, args: argparse.Namespace, rng: random.Random) -> dict[str, Any]:
    """Scan once, warm with one save, then time `args.saves` more."""
    for _ in range(600):
        try:
            call(base, "/health")
            break
        except OSError:
            time.sleep(0.2)
    project = call(base, "/api/v1/projects", {"name": "bench", "root_path": str(repo)})["id"]
    started = time.perf_counter()
    job = call(base, f"/api/v1/analyze/workspace?project_id={project}", post=True)["job_id"]
    while (state := call(base, f"/api/v1/analyze/jobs/{job}"))["status"] not in ("done", "failed"):
        time.sleep(1)
    if state["status"] != "done":
        raise SystemExit(f"workspace analysis failed: {state['error']}")
    scan = time.perf_counter() - started
    files = sorted(p for p in repo.rglob("*.py") if p.stat().st_size < 200_000)
    rng.shuffle(files)
    times: list[float] = []
    cold: list[float] = []
    for path in files:
        if len(times) == args.saves:
            break
        if not edit(path, rng):
            continue
        time.sleep(rng.uniform(*args.pause))  # think time; the deferred writes land in it
        body = {"project_id": project, "file_path": str(path), "version": len(times)}
        t = time.perf_counter()
        reply = call(base, "/api/v1/analyze/save", body)
        elapsed = time.perf_counter() - t
        assert reply["version"] == len(times) and not reply["failed"], reply
        if not cold:  # the first save builds what later ones reuse
            cold.append(elapsed)
            continue
        times.append(elapsed)
        print(f"{elapsed:.3f}s {path.relative_to(repo)}", file=sys.stderr, flush=True)
    ordered = sorted(times)
    return {
        "functions": state["result"]["functions"],
        "saves": len(times),
        "scan_s": round(scan, 1),
        "first_save_s": round(cold[0], 3),
        "p50_s": round(statistics.median(ordered), 3),
        "p95_s": round(ordered[max(0, -(-95 * len(ordered) // 100) - 1)], 3),
        "max_s": round(ordered[-1], 3),
    }


if __name__ == "__main__":
    main()
