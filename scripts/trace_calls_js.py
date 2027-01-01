#!/usr/bin/env python3
"""Runtime call pairs of a JS/TS repository, recorded while its own test suite runs.

    python scripts/trace_calls_js.py <installed repo> <out.json.gz> -- npx mocha test/

A copy of the repo gets one `__ax(id)` call at the top of every function body (same line, so
line numbers stay). It reads the stack: when the direct caller is project code, that
(caller file, caller line, callee) pair ran. Accessors are not callees: no call site names them.
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

SKIP = {"node_modules", ".git", "dist", "distribution", "coverage", "build"}
FUNCS = {
    "function_declaration",
    "generator_function_declaration",
    "method_definition",
    "function_expression",
    "function",
    "generator_function",
    "arrow_function",
}
LANGS = {
    **{s: tree_sitter_javascript.language() for s in (".js", ".jsx", ".mjs", ".cjs")},
    **{s: tree_sitter_typescript.language_typescript() for s in (".ts", ".mts", ".cts")},
    ".tsx": tree_sitter_typescript.language_tsx(),
}

RUNTIME = r"""
const fs = require('fs');
const out = process.env.AXIOM_JS_TRACE;
const seen = new Set();
globalThis.__ax = function __ax(id) {
  const limit = Error.stackTraceLimit;
  Error.stackTraceLimit = 2;
  const holder = {};
  Error.captureStackTrace(holder, __ax);
  const frames = String(holder.stack).split('\n');
  Error.stackTraceLimit = limit;
  const caller = frames[2];
  if (!caller || seen.has(id + caller)) return;
  seen.add(id + caller);
  const m = caller.match(/((?:file:\/\/)?\/[^():]+):(\d+):\d+\)?$/);
  if (m) fs.appendFileSync(out, id + '\t' + m[1] + '\t' + m[2] + '\n');
};
"""


def accessor(node: Node) -> bool:
    return node.type == "method_definition" and any(c.type in ("get", "set") for c in node.children)


def instrument(data: bytes, suffix: str, rel: str, table: list[list[Any]]) -> bytes:
    """`data` with a hook in every function body; `table[id]` is [file, first, last line]."""
    tree = Parser(Language(LANGS[suffix])).parse(data)
    edits: list[tuple[int, bytes]] = []
    todo = [tree.root_node]
    while todo:
        node = todo.pop()
        todo += node.children
        body = node.child_by_field_name("body") if node.type in FUNCS else None
        if body is None or accessor(node):
            continue
        i = len(table)
        table.append([rel, node.start_point[0] + 1, node.end_point[0] + 1])
        if body.type == "statement_block":
            at = body.start_byte + 1
            for child in body.named_children:  # stay behind 'use strict'
                first = child.named_children[:1]
                if child.type != "expression_statement" or not first or first[0].type != "string":
                    break
                at = child.end_byte
            edits.append((at, b";globalThis.__ax?.(%d);" % i))
        else:  # `x => expr`
            edits.append((body.start_byte, b"(globalThis.__ax?.(%d), " % i))
            edits.append((body.end_byte, b")"))
    out, pos = [], 0
    for at, text in sorted(edits, key=lambda e: e[0]):
        out += [data[pos:at], text]
        pos = at
    return b"".join([*out, data[pos:]])


def record(repo: Path, out: Path, command: list[str]) -> int:
    """Run `command` in an instrumented copy of `repo` and write the observed pairs to `out`."""
    table: list[list[Any]] = []
    with tempfile.TemporaryDirectory(dir=repo.parent, prefix="trace-") as tmp:
        work = Path(tmp) / repo.name
        shutil.copytree(repo, work, symlinks=True, ignore=shutil.ignore_patterns("node_modules"))
        for modules in repo.rglob("node_modules"):
            rel = modules.relative_to(repo)
            if "node_modules" not in rel.parts[:-1]:
                (work / rel).symlink_to(modules)
        for path in sorted(work.rglob("*")):
            rel = path.relative_to(work)
            if path.suffix not in LANGS or SKIP & set(rel.parts) or path.is_symlink():
                continue
            if path.name.endswith((".d.ts", ".d.mts", ".d.cts")) or not path.is_file():
                continue
            path.write_bytes(
                instrument(path.read_bytes(), path.suffix, rel.as_posix(), table),
            )
        runtime, log = Path(tmp) / "runtime.cjs", Path(tmp) / "calls.tsv"
        runtime.write_text(RUNTIME)
        log.touch()
        env = os.environ | {
            "NODE_OPTIONS": f"--require {runtime} --enable-source-maps",
            "AXIOM_JS_TRACE": str(log),
        }
        # jest runs tests in a vm context of its own: `--setupFiles {runtime}` defines the hook there
        command_ = [a.replace("{runtime}", str(runtime)) for a in command]
        code = subprocess.run(command_, cwd=work, env=env).returncode
        pairs = set()
        prefixes = (f"file://{work.resolve()}/", f"{work.resolve()}/")
        for line in log.read_text().splitlines():
            i, path_, at = line.split("\t")
            for prefix in prefixes:
                if path_.startswith(prefix) and "node_modules" not in path_:
                    pairs.add((path_[len(prefix) :], int(at), *table[int(i)]))
    out.parent.mkdir(parents=True, exist_ok=True)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    payload = {"commit": commit, "command": command, "exit": code, "calls": sorted(pairs)}
    out.write_bytes(gzip.compress(json.dumps(payload).encode(), mtime=0))
    print(f"{repo.name}: {len(pairs)} pairs, {len(table)} functions, tests exited {code}")
    return 0 if pairs else 1


def main() -> int:
    if len(sys.argv) < 5 or sys.argv[3] != "--":
        print(__doc__, file=sys.stderr)
        return 2
    return record(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[4:])


if __name__ == "__main__":
    sys.exit(main())
