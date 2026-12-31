# Select held-out CVE fix commits from OSV dumps and split them by repository into split files.
"""Run with ``python -I``. Repositories are untrusted: bare fetch and `cat-file` only.

``fresh`` picks advisories published on or after ``--since`` from repositories that are not in
split.json (one commit per repository, ordered by sha256 of seed, repository and commit, at
most ``--per-class`` per class) and writes rows with their fixed hunks:

    python -I eval/cve_detect/select.py fresh --osv PyPI.zip npm.zip --since 2026-09-01

The dumps are https://osv-vulnerabilities.storage.googleapis.com/{PyPI,npm}/all.zip.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

logger = logging.getLogger("select")
HERE = Path(__file__).resolve().parent
SEED = "axiom-cve-1"
MAX_CHANGED_FILES = 20
MAX_LINE = 5000
EXTS = (".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
CWE = {
    "CWE-22": "path_traversal", "CWE-23": "path_traversal", "CWE-77": "command_injection",
    "CWE-78": "command_injection", "CWE-88": "command_injection", "CWE-79": "xss",
    "CWE-80": "xss", "CWE-89": "sql_injection", "CWE-94": "code_injection",
    "CWE-95": "code_injection", "CWE-502": "deserialization", "CWE-601": "open_redirect",
    "CWE-611": "xxe", "CWE-918": "ssrf", "CWE-943": "nosql_injection", "CWE-1336": "ssti",
    "CWE-113": "header_injection", "CWE-295": "verify_disabled", "CWE-798": "hardcoded_secret",
}  # fmt: skip
_COMMIT = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)/commit/([0-9a-f]{40})\b")
_REPO = re.compile(r"github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")
_SKIP = re.compile(
    r"(^|/)(tests?|__tests__|spec|node_modules|vendor|dist|build|examples?)/"
    r"|\.min\.js$|\.(test|spec)\.|(^|/)test_"
)


def fix_commits(record: dict[str, Any]) -> list[tuple[str, str]]:
    """(owner/repo, sha) of one OSV record: GIT-range ``fixed`` events, else commit links."""
    out: list[tuple[str, str]] = []
    for affected in record.get("affected", []):
        for rng in affected.get("ranges", []):
            m = _REPO.search(rng.get("repo", ""))
            if rng.get("type") == "GIT" and m:
                out += [
                    (m[1].lower(), e["fixed"])
                    for e in rng.get("events", [])
                    if re.fullmatch(r"[0-9a-f]{40}", e.get("fixed", ""))
                ]
    if not out:
        for ref in record.get("references", []):
            if m := _COMMIT.match(ref.get("url", "")):
                out.append((m[1].lower(), m[2]))
    return list(dict.fromkeys(out))


def candidates(dumps: list[Path], since: str, skip: set[str], seed: str) -> list[dict[str, Any]]:
    """One row per unseen repository, in seeded hash order."""
    rows: list[dict[str, Any]] = []
    for dump in dumps:
        with zipfile.ZipFile(dump) as z:
            for name in z.namelist():
                if name.startswith("MAL-"):
                    continue
                rec = json.loads(z.read(name))
                if rec.get("withdrawn") or rec.get("published", "") < since:
                    continue
                ids = rec.get("database_specific", {}).get("cwe_ids", [])
                classes = sorted(CWE[c] for c in ids if c in CWE)
                for repo, sha in fix_commits(rec) if classes else []:
                    if repo.lower() not in skip:
                        rows.append({"repo": repo, "commit": sha, "class": classes[0]})
    rows.sort(key=lambda r: hashlib.sha256(f"{seed}{r['repo']}{r['commit']}".encode()).hexdigest())
    seen: set[str] = set()
    out = []
    for r in rows:
        if r["repo"] not in seen:
            seen.add(r["repo"])
            out.append(r)
    return out


def hunks_of(row: dict[str, Any]) -> dict[str, list[tuple[int, int]]] | None:
    """Old-side hunks of the source files the fix changed; None when unusable."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    with tempfile.TemporaryDirectory() as tmp:

        def git(*a: str) -> bytes:
            cmd = ["git", "--git-dir", tmp, "-c", "protocol.allow=never"]
            cmd += ["-c", "protocol.https.allow=always", *a]
            return subprocess.run(cmd, capture_output=True, check=True, timeout=120, env=env).stdout

        sha = row["commit"]
        try:
            git("init", "--bare", "-q")
            git("remote", "add", "origin", f"https://github.com/{row['repo']}.git")
            git("fetch", "-q", "--depth", "2", "--no-tags", "--filter=blob:limit=1500001",
                "origin", sha)  # fmt: skip
            diff = git("diff", "--no-ext-diff", "--no-textconv", "-M", "--unified=0",
                       f"{sha}^", sha).decode("utf-8", "replace")  # fmt: skip
            hunks: dict[str, list[tuple[int, int]]] = collections.defaultdict(list)
            path, header = None, False
            for line in diff.split("\n"):
                if line.startswith("diff --git "):
                    path, header = None, True
                elif header and line.startswith("--- a/"):
                    path = line[6:].rstrip("\t")
                elif m := _HUNK.match(line):
                    header = False
                    if path:
                        hunks[path].append((int(m[1]), int(m[2] or 1)))
            keep = {
                p: h
                for p, h in hunks.items()
                if p.endswith(EXTS)
                and not _SKIP.search(p)
                and ".." not in p.split("/")
                and not p.startswith("/")
            }
            if not keep or len(keep) > MAX_CHANGED_FILES:
                return None
            for p in list(keep):
                blob = git("cat-file", "blob", f"{sha}^:{p}")
                if any(len(line) > MAX_LINE for line in blob.split(b"\n")):
                    del keep[p]
            return keep or None
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            logger.warning("%s: %s", row["repo"], type(exc).__name__)
            return None


def assign_split(rows: list[dict[str, Any]], advisories: dict[str, list[str]]) -> None:
    """Mark rows dev (60%) or test (40%) per class; repositories that share an advisory stay
    together. Deterministic: groups are taken in sha256 order of their first repository."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in rows:
        for a in advisories.get(r["commit"], []):
            parent[find(a)] = find(r["repo"].lower())
    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in rows:
        groups[find(r["repo"].lower())].append(r)
    total = collections.Counter(r["class"] for r in rows)
    share = {"dev": 0.6, "test": 0.4}
    have: dict[str, collections.Counter[str]] = {s: collections.Counter() for s in share}
    for group in sorted(
        groups.values(),
        key=lambda g: hashlib.sha256(min(r["repo"].lower() for r in g).encode()).hexdigest(),
    ):
        count = collections.Counter(r["class"] for r in group)
        side = max(
            share,
            key=lambda s: sum(n * (share[s] - have[s][k] / total[k]) for k, n in count.items()),
        )
        have[side] += count
        for r in group:
            r["split"] = side


def main() -> None:
    """Write fresh.json."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["fresh"])
    ap.add_argument("--osv", type=Path, nargs="+", required=True)
    ap.add_argument("--since", required=True)
    ap.add_argument("--seed", default=SEED)
    ap.add_argument("--per-class", type=int, default=20)
    ap.add_argument("--out", type=Path, default=HERE / "fresh.json")
    args = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    seen = {r["repo"].lower() for r in json.loads((HERE / "split.json").read_text())}
    pool = candidates(args.osv, args.since, seen, args.seed)
    by_class: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in pool:
        by_class[r["class"]].append(r)
    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(6) as ex:
        for members in by_class.values():
            got: list[dict[str, Any]] = []
            for i in range(0, len(members), 12):
                batch = members[i : i + 12]
                for r, hunks in zip(batch, ex.map(hunks_of, batch), strict=True):
                    if hunks and len(got) < args.per_class:
                        got.append({**r, "split": "fresh", "hunks": hunks})
                if len(got) >= args.per_class:
                    break
            rows += got
    for i, r in enumerate(rows):
        r["i"] = 1000 + i
    args.out.write_text(json.dumps(rows, separators=(",", ":")))
    print(len(rows), collections.Counter(r["class"] for r in rows))


if __name__ == "__main__":
    main()
