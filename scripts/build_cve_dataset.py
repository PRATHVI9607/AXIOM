# Build a function-level vulnerability dataset from OSV advisories and their fix commits.
"""Label = the function overlaps a line the fix removed or changed, in the pre-fix snapshot.

Filters, which shape the dataset: fix commits changing more than 20 source files are dropped, as
are snapshots with more than 3000 source files (``--max-files``). Only Python, JavaScript and
TypeScript; tests, vendored directories, ``*.min.js``, files over MAX_FILE_BYTES or with a line
over 5000 characters are skipped; a snapshot needs at least one labelled function. A repository
whose fetched objects exceed MAX_REPO_BYTES is abandoned.

Run with ``python -I``: repositories are untrusted. They are fetched into bare git repos, read
through ``git cat-file`` (never checked out, never executed) and deleted after processing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from axiom.cli import is_test_path  # noqa: E402
from axiom.services.ast_service import (  # noqa: E402
    IGNORE_DIRS,
    MAX_FILE_BYTES,
    ParsedFunction,
    get_parser,
)

logger = logging.getLogger("build_cve_dataset")

OSV_URL = "https://osv-vulnerabilities.storage.googleapis.com/{}/all.zip"
EXTS = (".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx")
MAX_LINE = 5000  # longer lines mean minified/generated code
MAX_CHANGED_FILES = 20  # larger "fix" commits are releases or refactors
MAX_REPO_BYTES = 500_000_000  # fetched objects of one repo; the work directory may be a tmpfs
DEFAULT_OUT = Path(tempfile.gettempdir()) / "axiom-cve"
# git sees no user or system config, offers no credentials and speaks only https.
GIT_CONFIG = (
    "core.quotePath=false",
    "credential.helper=",
    "protocol.allow=never",
    "protocol.https.allow=always",
)
_COMMIT_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+?)/commit/([0-9a-f]{40})\b")
_REPO_URL = re.compile(r"github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+")

Hunks = dict[str, list[tuple[int, int]]]  # old path -> [(old start line, old line count)]


def parse_record(record: dict[str, Any]) -> list[tuple[str, str]]:
    """(owner/repo, fix sha) pairs of one OSV record.

    GIT-range ``fixed`` events are preferred. npm advisories almost never carry them, so
    github.com ``/commit/<sha>`` references are the fallback.
    """
    if record.get("withdrawn") or str(record.get("id", "")).startswith("MAL-"):
        return []
    out: list[tuple[str, str]] = []
    for affected in record.get("affected", []):
        for rng in affected.get("ranges", []):
            m = _REPO_URL.search(rng.get("repo", ""))
            if rng.get("type") != "GIT" or not m:
                continue
            out += [
                (m[1].lower(), e["fixed"])
                for e in rng.get("events", [])
                if re.fullmatch(r"[0-9a-f]{40}", e.get("fixed", ""))
            ]
    if not out:
        for ref in record.get("references", []):
            if m := _COMMIT_URL.match(ref.get("url", "")):
                out.append((m[1].lower(), m[2]))
    return list(dict.fromkeys(out))


def collect_advisories(
    records: Iterable[dict[str, Any]],
) -> dict[str, dict[str, dict[str, set[str]]]]:
    """repo -> fix sha -> {"ids": advisory ids, "cwe": CWE ids}."""
    repos: dict[str, dict[str, dict[str, set[str]]]] = {}
    for rec in records:
        cwe = (rec.get("database_specific") or {}).get("cwe_ids") or []
        for repo, sha in parse_record(rec):
            entry = repos.setdefault(repo, {}).setdefault(sha, {"ids": set(), "cwe": set()})
            entry["ids"].add(rec["id"])
            entry["cwe"].update(cwe)
    return repos


def parse_diff(diff: str) -> Hunks:
    """Old-side hunks of a ``git diff --unified=0``; added files have none."""
    hunks: Hunks = {}
    path, in_header = None, False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, in_header = None, True
        elif in_header and line.startswith("--- a/"):
            path = line[6:].rstrip("\t")
        elif m := _HUNK.match(line):
            in_header = False
            if path:
                hunks.setdefault(path, []).append((int(m[1]), int(m[2] or 1)))
    return hunks


def label_functions(spans: list[tuple[int, int]], hunks: list[tuple[int, int]]) -> set[int]:
    """Indices of the innermost functions (``spans`` of one file) that the hunks touch.

    Removed/modified lines label the smallest span holding each line. A pure insertion
    (count 0, after line ``start``) labels the smallest span it falls strictly inside.
    """
    hit: set[int] = set()
    for start, count in hunks:
        for line in range(start, start + max(count, 1)):
            inside = [
                (hi - lo, i)
                for i, (lo, hi) in enumerate(spans)
                if lo <= line and (line <= hi if count else line < hi)
            ]
            if inside:
                hit.add(min(inside)[1])
    return hit


def wanted(path: str) -> bool:
    """Source file the dataset uses: supported language, not test, vendored or minified."""
    parts = path.split("/")
    return (
        path.endswith(EXTS)
        and not path.endswith(".min.js")
        and not any(p in IGNORE_DIRS for p in parts[:-1])
        and not is_test_path(path)
    )


def _rank(*key: str) -> str:
    """Stable pseudo-random order."""
    return hashlib.sha256("/".join(key).encode()).hexdigest()


def _git_env() -> dict[str, str]:
    """No inherited ``GIT_*`` settings or askpass; HOME is empty so no ``~/.netrc`` is read."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "SSH_ASKPASS"}
    return {
        **env,
        "HOME": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_LAZY_FETCH": "1",
    }


def _git_argv(repo_dir: Path, *args: str) -> list[str]:
    config = [arg for pair in GIT_CONFIG for arg in ("-c", pair)]
    return ["git", "--git-dir", str(repo_dir), *config, *args]


def _git(repo_dir: Path, *args: str, data: bytes | None = None, timeout: int = 180) -> bytes:
    return subprocess.run(
        _git_argv(repo_dir, *args),
        input=data,
        capture_output=True,
        check=True,
        timeout=timeout,
        env=_git_env(),
    ).stdout


class RepoTooLarge(Exception):
    """A repository's fetched objects exceed MAX_REPO_BYTES."""


def fetch_commit(repo_dir: Path, url: str, sha: str) -> None:
    """Fetch a commit and its parent, leaving out blobs too large to be parsed.

    Raises RepoTooLarge when the repository directory has outgrown MAX_REPO_BYTES.
    """
    # a named remote makes this a partial clone, which may lack the filtered blobs
    _git(repo_dir, "config", "remote.origin.url", url)
    limit = f"--filter=blob:limit={MAX_FILE_BYTES + 1}"
    fetch = ("fetch", "-q", "--depth", "2", "--no-tags", "--no-recurse-submodules")
    _git(repo_dir, *fetch, limit, "origin", sha)
    size = sum(f.stat().st_size for f in repo_dir.rglob("*") if f.is_file())
    if size > MAX_REPO_BYTES:
        raise RepoTooLarge(f"{size} bytes fetched")


def _blob_sizes(repo_dir: Path, shas: Iterable[str]) -> dict[str, int]:
    """sha -> size of the blobs that are present; filtered-out ones are absent."""
    query = "".join(f"{s}\n" for s in dict.fromkeys(shas)).encode()
    sizes = {}
    for row in _git(repo_dir, "cat-file", "--batch-check", data=query).decode().splitlines():
        parts = row.split()
        if parts[1] == "blob":
            sizes[parts[0]] = int(parts[2])
    return sizes


def _read_blobs(repo_dir: Path, shas: list[str]) -> Iterator[bytes | None]:
    """Blob contents one at a time, in order; None for a missing object or a non-blob."""
    argv = _git_argv(repo_dir, "cat-file", "--batch")
    with subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=_git_env()
    ) as proc:
        assert proc.stdin and proc.stdout
        try:
            for sha in shas:
                proc.stdin.write(f"{sha}\n".encode())
                proc.stdin.flush()
                header = proc.stdout.readline().split()
                if not header:
                    raise subprocess.SubprocessError("git cat-file stopped early")
                if header[-1] == b"missing":
                    yield None
                    continue
                body = proc.stdout.read(int(header[2]) + 1)[:-1]
                yield body if header[1] == b"blob" else None
        finally:
            proc.kill()


def _tree(repo_dir: Path, rev: str) -> dict[str, str]:
    """path -> blob sha of the wanted regular files at ``rev`` that are small enough."""
    files = {}
    for row in _git(repo_dir, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not row:
            continue
        meta, _, raw = row.partition(b"\t")
        mode, kind, sha = meta.split()
        path = raw.decode("utf-8", "replace")
        if kind == b"blob" and mode != b"120000" and wanted(path):
            files[path] = sha.decode()
    sizes = _blob_sizes(repo_dir, files.values())
    return {p: s for p, s in files.items() if sizes.get(s, MAX_FILE_BYTES + 1) <= MAX_FILE_BYTES}


def _patch(repo_dir: Path, parent: str, sha: str) -> str:
    """Zero-context diff of the fix, leaving out files whose blobs were not fetched."""
    raw = _git(repo_dir, "diff", "--raw", "-z", "--no-renames", "--no-abbrev", parent, sha)
    fields = raw.split(b"\0")[:-1]
    sides = []  # (path, blob shas that must be readable)
    for meta, name in zip(fields[::2], fields[1::2], strict=True):
        _, _, old, new, _ = meta.decode().split()
        sides.append((os.fsdecode(name), [s for s in (old, new) if s.strip("0")]))
    present = _blob_sizes(repo_dir, (s for _, shas in sides for s in shas))
    skip = [
        f":(top,exclude,literal){path}"
        for path, shas in sides
        if any(s not in present for s in shas)
    ]
    diff = ("diff", "--no-ext-diff", "--no-textconv", "-M", "--unified=0", parent, sha)
    return _git(repo_dir, *diff, "--", ":(top)", *skip).decode("utf-8", "replace")


def snapshot_sample(
    repo_dir: Path,
    sha: str,
    max_files: int,
    parsed: dict[tuple[str, str], list[ParsedFunction]],
) -> dict[str, int] | None:
    """Counts for the parent of fix commit ``sha``; None if nothing to label.

    A snapshot with more than ``max_files`` source files is skipped whole.
    """
    parent = f"{sha}^"
    tree = _tree(repo_dir, parent)
    if len(tree) > max_files:
        logger.warning("skipped %s: %d source files", sha[:10], len(tree))
        return None
    hunks = {p: h for p, h in parse_diff(_patch(repo_dir, parent, sha)).items() if p in tree}
    if not hunks or len(hunks) > MAX_CHANGED_FILES:
        return None
    paths = sorted(tree)
    todo = [p for p in paths if (p, tree[p]) not in parsed]
    for path, blob in zip(todo, _read_blobs(repo_dir, [tree[p] for p in todo]), strict=True):
        if blob is None:
            parsed[path, tree[path]] = []
            continue
        text = blob.decode("utf-8", "replace")
        minified = any(len(line) > MAX_LINE for line in text.split("\n"))
        parsed[path, tree[path]] = [] if minified else get_parser().parse_file(path, text)
    functions: set[str] = set()
    positive: set[str] = set()
    for path in paths:
        fns = parsed[path, tree[path]]
        functions.update(f.id for f in fns)
        if path in hunks:
            spans = [(f.start_line, f.end_line) for f in fns]
            positive |= {fns[i].id for i in label_functions(spans, hunks[path])}
    if not positive:
        return None
    return {"files": len(paths), "functions": len(functions), "positives": len(positive)}


class _Timeout(BaseException):
    """Not an Exception, so the parser's catch-all cannot swallow it."""


def _alarm(*_: Any) -> None:
    raise _Timeout


def cache_path(out: Path, repo: str, suffix: str) -> Path:
    """Per-repo cache file. Appends: ``Path.with_suffix`` would merge ``a.js`` and ``a.py``."""
    return out / "samples" / f"{repo.replace('/', '__')}{suffix}"


def process_repo(
    repo: str, eco: str, fixes: list[tuple[str, list[str], list[str]]], out: Path, max_files: int
) -> list[dict[str, Any]]:
    """Fetch and label every fix commit of one repo; writes ``<repo>.json``.

    A ``.retry`` marker records an incomplete result, which the next run builds again.
    """
    meta_path, retry = cache_path(out, repo, ".json"), cache_path(out, repo, ".retry")
    if meta_path.exists() and not retry.exists():
        return list(json.loads(meta_path.read_text()))
    repo_dir = out / "repos" / repo.replace("/", "__")
    shutil.rmtree(repo_dir, ignore_errors=True)
    meta: list[dict[str, Any]] = []
    parsed: dict[tuple[str, str], list[ParsedFunction]] = {}
    incomplete = False
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(900)
    try:
        repo_dir.mkdir(parents=True)
        _git(repo_dir, "init", "--bare", "-q")
        for sha, ids, cwe in fixes:
            try:
                url = f"https://github.com/{repo}.git"
                fetch_commit(repo_dir, url, sha)
                res = snapshot_sample(repo_dir, sha, max_files, parsed)
            except RepoTooLarge as exc:  # permanent, so not marked for retry
                logger.warning("abandoned %s: %s", repo, exc)
                break
            except (subprocess.SubprocessError, OSError, ValueError, RecursionError) as exc:
                logger.warning("failed %s@%s: %s", repo, sha[:10], exc)
                incomplete |= isinstance(exc, (subprocess.SubprocessError, OSError))
                continue
            if res is None:
                continue
            meta.append(
                {
                    "repo": repo,
                    "ecosystem": eco,
                    "commit": sha,
                    "advisories": ids,
                    "cwe": cwe,
                    **res,
                }
            )
    except _Timeout:
        incomplete = True
        logger.warning("%s: time budget exceeded, keeping %d commits", repo, len(meta))
    finally:
        signal.alarm(0)
        shutil.rmtree(repo_dir, ignore_errors=True)
    meta_path.write_text(json.dumps(meta))
    if incomplete:
        retry.touch()
    else:
        retry.unlink(missing_ok=True)
    return meta


def check_params(out: Path, params: dict[str, int]) -> None:
    """Refuse to resume over cached samples that were built with other parameters."""
    path = out / "samples" / "params.json"
    if path.exists() and json.loads(path.read_text()) != params:
        raise SystemExit(f"{path.parent} was built with other parameters; use a new --out")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(params))


def load_records(eco: str, out: Path) -> Iterable[dict[str, Any]]:
    """OSV records of one ecosystem, from the cached data dump."""
    path = out / "osv" / f"{eco}.zip"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        url = OSV_URL.format(eco)
        with (
            urllib.request.urlopen(url, timeout=60) as response,  # noqa: S310 - fixed https URL
            tmp.open("wb") as sink,
        ):
            shutil.copyfileobj(response, sink)
        tmp.rename(path)
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            if not name.startswith("MAL-"):
                yield json.loads(z.read(name))


def select_repos(
    out: Path, per_eco: int, per_repo: int, exclude: set[str]
) -> list[tuple[str, str, list[tuple[str, list[str], list[str]]]]]:
    """A reproducible random sample of advisory repos (name-hash order), ``per_eco`` each."""
    taken: set[str] = set()
    exclude = {name.lower() for name in exclude}
    jobs = []
    for eco in ("PyPI", "npm"):
        repos = collect_advisories(load_records(eco, out))
        names = [
            r
            for r in repos
            if r not in taken and r.split("/")[1].lower() not in exclude and ".." not in r
        ]
        for repo in sorted(names, key=_rank)[:per_eco]:
            taken.add(repo)
            fixes = sorted(repos[repo].items(), key=lambda kv: _rank(kv[0]))[:per_repo]
            jobs.append(
                (repo, eco, [(s, sorted(e["ids"]), sorted(e["cwe"])) for s, e in fixes])
            )  # fmt: skip
    return jobs


def write_manifest(path: Path, params: dict[str, Any], samples: list[dict[str, Any]]) -> None:
    """One line per sample, sorted, so diffs stay readable."""
    rows = sorted(samples, key=lambda s: (s["repo"], s["commit"]))
    body = ",\n".join(json.dumps(r, separators=(",", ":")) for r in rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    head = json.dumps(params)[1:-1]
    path.write_text(f'{{{head},\n"samples":[\n{body}\n]}}\n')


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--manifest", type=Path, help="default: <out>/manifest.json")
    ap.add_argument("--repos", type=int, default=150, help="repos per ecosystem")
    ap.add_argument("--commits", type=int, default=4, help="fix commits per repo")
    ap.add_argument("--max-files", type=int, default=3000, help="skip larger snapshots")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    check_params(a.out, {"commits": a.commits, "max_files": a.max_files})
    corpus = yaml.safe_load((ROOT / "eval" / "corpus.yaml").read_text(encoding="utf-8"))
    exclude = {n.lower() for n in corpus["repos"]}  # keep the eval corpus unseen
    jobs = select_repos(a.out, a.repos, a.commits, exclude)
    samples: list[dict[str, Any]] = []
    with ProcessPoolExecutor(a.jobs) as pool:
        futures = {
            pool.submit(process_repo, repo, eco, fixes, a.out, a.max_files): repo
            for repo, eco, fixes in jobs
        }
        for i, fut in enumerate(as_completed(futures), 1):
            try:
                samples += fut.result()
            except Exception as exc:  # noqa: BLE001 - one bad repo must not stop the build
                logger.warning("%s failed: %r", futures[fut], exc)
            if i % 25 == 0 or i == len(futures):
                print(f"{i}/{len(futures)} repos, {len(samples)} samples", flush=True)
    params = {"repos_per_ecosystem": a.repos, "commits_per_repo": a.commits,
              "max_files": a.max_files}  # fmt: skip
    write_manifest(a.manifest or a.out / "manifest.json", params, samples)
    print(
        f"repos with data: {len({s['repo'] for s in samples})}  samples: {len(samples)}  "
        f"functions: {sum(s['functions'] for s in samples)}  "
        f"positives: {sum(s['positives'] for s in samples)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
