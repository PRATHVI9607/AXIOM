# Calibrated fusion of AXIOM's evidence: numpy logistic regression plus isotonic calibration.
"""Collect evidence features for CVE fix commits, then train and judge a fusion model.

Fixed before any result was seen:
- split by repo groups (same name or shared advisory); 15% of groups are the held-out test,
  except groups with a repo the detection rules were written against (cve_detect dev split);
- L2 strength chosen by 5-fold repo-group CV (log loss), isotonic fit on the out-of-fold scores;
- the model and the logistic baseline train on the clean "changed" labels;
- SHIP only if, on the test repos, the model beats BOTH the rule score and the baseline in
  ROC-AUC and PR-AUC on BOTH noisy and clean labels, each paired 95% interval above zero.

    python -I scripts/train_fusion.py collect --work DIR
    python -I scripts/train_fusion.py train --work DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import yaml

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent)]

import build_cve_dataset as ds  # noqa: E402
from cve_labels import Files, clean_labels  # noqa: E402

from axiom.services.ast_service import ParsedFunction, get_parser  # noqa: E402
from axiom.services.gnn_service import IntentGraph, get_gnn  # noqa: E402
from axiom.services.patch_service import PatchGenerator  # noqa: E402

logger = logging.getLogger("train_fusion")

LANGUAGE = {".py": "python", ".ts": "typescript", ".tsx": "typescript"}  # else javascript
FOLDS = 5
L2_GRID = (0.1, 1.0, 10.0, 100.0)
CHUNK = 200_000
# columns the logistic baseline may use: which signals fired, size, call degree, language
BASELINE_PREFIXES = ("signal:", "size:", "lang:")

Row = dict[str, float]


# ── evidence features ───────────────────────────────


def graph_features(graph: IntentGraph, patches: dict[str, list[str]]) -> dict[str, Row]:
    """node id -> sparse evidence features. New node features and signals are picked up by name."""
    nodes = graph.nodes
    callers: dict[str, list[str]] = {}
    callees: dict[str, list[str]] = {}
    for edge in graph.call_edges():
        if edge.source in nodes and edge.target in nodes:
            callees.setdefault(edge.source, []).append(edge.target)
            callers.setdefault(edge.target, []).append(edge.source)
    out: dict[str, Row] = {}
    for nid, node in nodes.items():
        row: Row = {"rule": node.risk_score, f"lang:{node.language}": 1.0}
        for name, value in node.features.items():
            if name in ("loc", "branches", "fan_in", "fan_out"):
                row[f"size:{name}"] = float(np.log1p(value))
            elif name == "risk_breakdown":
                for signal_name, part in value.items():
                    if part:
                        row[f"part:{signal_name}"] = float(part)
            elif name == "signals":
                for signal_name in value:
                    row[f"signal:{signal_name}"] = 1.0
            elif name == "taint":
                for verdict in value.values():
                    row[f"taint:{verdict}"] = row.get(f"taint:{verdict}", 0.0) + 1.0
            elif isinstance(value, (bool, int, float)):
                row[f"node:{name}"] = float(value)
            elif isinstance(value, str):
                row[f"node:{name}={value}"] = 1.0
        for pattern in patches.get(nid, ()):
            row[f"patch:{pattern}"] = row.get(f"patch:{pattern}", 0.0) + 1.0
        for side, near in (("callers", callers.get(nid, [])), ("callees", callees.get(nid, []))):
            if near:
                row[f"near:{side}_max_rule"] = max(nodes[i].risk_score for i in near)
                flagged = sum(bool(nodes[i].features.get("signals")) for i in near)
                if flagged:
                    row[f"near:{side}_flagged"] = float(np.log1p(flagged))
        out[nid] = row
    return out


def patch_findings(path: str, text: str, fns: Sequence[ParsedFunction]) -> dict[str, list[str]]:
    """function id -> patch detector patterns found inside it (innermost function)."""
    language = LANGUAGE.get(Path(path).suffix, "javascript")
    _, found = PatchGenerator()._findings(text, language)  # detection only, no patch synthesis
    out: dict[str, list[str]] = {}
    spans = [(f.start_line, f.end_line) for f in fns]
    for finding in found:
        for i in ds.label_functions(spans, [(finding.line, 1)]):
            out.setdefault(fns[i].id, []).append(finding.pattern)
    return out


class _Parsed(NamedTuple):
    files: Files
    patches: dict[str, list[str]]


def _parse_tree(
    repo_dir: Path, tree: dict[str, str], cache: dict[tuple[str, str], tuple[Any, Any]]
) -> _Parsed:
    todo = [p for p in tree if (p, tree[p]) not in cache]
    for path, blob in zip(todo, ds._read_blobs(repo_dir, [tree[p] for p in todo]), strict=True):
        fns: list[ParsedFunction] = []
        patches: dict[str, list[str]] = {}
        text = blob.decode("utf-8", "replace") if blob is not None else ""
        if not any(len(line) > ds.MAX_LINE for line in text.split("\n")):
            fns = get_parser().parse_file(path, text)
            patches = patch_findings(path, text, fns)
        cache[path, tree[path]] = (fns, patches)
    files = {p: cache[p, tree[p]][0] for p in sorted(tree)}
    patches = {k: v for p in tree for k, v in cache[p, tree[p]][1].items()}
    return _Parsed(files, patches)


def _features(parsed: _Parsed) -> tuple[list[str], dict[str, Row]]:
    functions = [f for fns in parsed.files.values() for f in fns]
    graph = get_gnn().build_graph(functions)
    return list(graph.nodes), graph_features(graph, parsed.patches)


class Snapshot(NamedTuple):
    """One fix commit: features before the fix, both label sets and pre/post pairs."""

    rows: list[Row]
    noisy: np.ndarray  # 0/1
    clean: np.ndarray  # 0/1, -1 = touched but not cleanly changed (excluded)
    pre: list[int]  # row index of each changed function that still exists after the fix
    post: list[Row]  # its features after the fix, same order
    single: bool


def snapshot(
    repo_dir: Path,
    sha: str,
    cache: dict[tuple[str, str], tuple[Any, Any]],
    max_files: int = 3000,
) -> Snapshot | None:
    """Evidence and labels for fix commit ``sha``; None when no function was touched."""
    parent = f"{sha}^"
    tree = ds._tree(repo_dir, parent)
    if len(tree) > max_files:
        return None
    hunks = {p: h for p, h in ds.parse_diff(ds._patch(repo_dir, parent, sha)).items() if p in tree}
    if not hunks or len(hunks) > ds.MAX_CHANGED_FILES:
        return None
    before = _parse_tree(repo_dir, tree, cache)
    after = _parse_tree(repo_dir, ds._tree(repo_dir, sha), cache)
    labels = clean_labels(before.files, after.files, hunks)
    if not labels.touched:
        return None
    ids, rows = _features(before)
    at = {nid: i for i, nid in enumerate(ids)}
    noisy = np.array([i in labels.touched for i in ids], np.int8)
    clean = np.where(noisy == 1, -1, 0).astype(np.int8)
    clean[[at[i] for i in labels.changed]] = 1
    paired = {k: v for k, v in labels.changed.items() if v is not None}
    post_rows: dict[str, Row] = _features(after)[1] if paired else {}
    keep = [(at[k], post_rows[v.id]) for k, v in paired.items() if v.id in post_rows]
    return Snapshot(
        [rows[i] for i in ids], noisy, clean, [i for i, _ in keep], [r for _, r in keep],
        labels.single,
    )  # fmt: skip


def _pack(rows: Sequence[Row], names: dict[str, int]) -> np.ndarray:
    """(row, column, value) triplets; ``names`` grows as new features appear."""
    triplets = [
        (i, names.setdefault(k, len(names)), v)
        for i, row in enumerate(rows)
        for k, v in row.items()
    ]
    return np.array(triplets, np.float32).reshape(-1, 3)


def save_repo(path: Path, repo: str, samples: list[tuple[list[str], Snapshot]]) -> None:
    """``<path>.npz`` plus the ``<path>.json`` that marks the repo as done."""
    names: dict[str, int] = {}
    arrays: dict[str, np.ndarray] = {}
    meta = []
    for i, (advisories, s) in enumerate(samples):
        arrays |= {
            f"x{i}": _pack(s.rows, names),
            f"post{i}": _pack(s.post, names),
            f"pre{i}": np.array(s.pre, np.int64),
            f"noisy{i}": s.noisy,
            f"clean{i}": s.clean,
        }
        meta.append({"advisories": advisories, "single": s.single})
    if samples:
        np.savez_compressed(f"{path}.npz", **arrays)  # type: ignore[arg-type]
    Path(f"{path}.json").write_text(
        json.dumps({"repo": repo, "features": list(names), "samples": meta})
    )


class _Timeout(BaseException):
    """Not an Exception, so the parser's catch-all cannot swallow it."""


def _alarm(*_: Any) -> None:
    raise _Timeout


def collect_repo(repo: str, fixes: list[tuple[str, list[str], list[str]]], work: Path) -> int:
    """Fetch and featurise every fix of one repo; returns the number of samples."""
    out = work / "features" / repo.replace("/", "__")
    done = Path(f"{out}.json")
    if done.exists():
        return len(json.loads(done.read_text())["samples"])
    repo_dir = work / "repos" / repo.replace("/", "__")
    shutil.rmtree(repo_dir, ignore_errors=True)
    samples: list[tuple[list[str], Snapshot]] = []
    cache: dict[tuple[str, str], tuple[Any, Any]] = {}
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(900)
    try:
        repo_dir.mkdir(parents=True)
        ds._git(repo_dir, "init", "--bare", "-q")
        for sha, advisories, _ in fixes:
            try:
                ds.fetch_commit(repo_dir, f"https://github.com/{repo}.git", sha)
                found = snapshot(repo_dir, sha, cache)
            except ds.RepoTooLarge as exc:
                logger.warning("abandoned %s: %s", repo, exc)
                break
            except (subprocess.SubprocessError, OSError, ValueError, RecursionError) as exc:
                logger.warning("failed %s@%s: %s", repo, sha[:10], exc)
                continue
            if found is not None:
                samples.append((advisories, found))
    except _Timeout:
        logger.warning("%s: time budget exceeded, keeping %d commits", repo, len(samples))
    finally:
        signal.alarm(0)
        shutil.rmtree(repo_dir, ignore_errors=True)
    save_repo(out, repo, samples)
    return len(samples)


def collect(work: Path, repos: int, commits: int, jobs: int) -> None:
    """Featurise the OSV fix commits of ``repos`` repositories per ecosystem."""
    (work / "features").mkdir(parents=True, exist_ok=True)
    corpus = yaml.safe_load((ds.ROOT / "eval" / "corpus.yaml").read_text(encoding="utf-8"))
    exclude = {n.lower() for n in corpus["repos"]}
    todo = ds.select_repos(work, repos, commits, exclude)
    total = 0
    with ProcessPoolExecutor(jobs) as pool:
        futures = {pool.submit(collect_repo, r, fixes, work): r for r, _, fixes in todo}
        for i, future in enumerate(as_completed(futures), 1):
            try:
                total += future.result()
            except Exception as exc:  # noqa: BLE001 - one bad repo must not stop the run
                logger.warning("%s failed: %r", futures[future], exc)
            if i % 25 == 0 or i == len(futures):
                print(f"{i}/{len(futures)} repos, {total} samples", flush=True)


# ── data ────────────────────────────────────────────


class Data(NamedTuple):
    """All snapshots stacked; ``x_post`` row i is the fixed version of ``x`` row ``pre[i]``."""

    names: list[str]
    x: np.ndarray
    noisy: np.ndarray
    clean: np.ndarray
    single: np.ndarray  # row belongs to a single-function fix
    group: np.ndarray  # repo-group index of each row
    groups: list[str]  # the name that places each group in a split
    x_post: np.ndarray
    pre: np.ndarray
    tuned: np.ndarray  # per group: detection rules were written against one of its repos
    repos: list[list[str]]  # repo names per group


def repo_groups(repos: Sequence[str], advisories: Sequence[Sequence[str]]) -> list[str]:
    """Group key per repo: repos sharing a name (forks) or an advisory get the same key."""
    parent: dict[str, str] = {}

    def find(key: str) -> str:
        while parent.setdefault(key, key) != key:
            parent[key] = key = parent[parent[key]]
        return key

    nodes = ["repo:" + r.lower().rsplit("/", 1)[-1] for r in repos]
    for node, ids in zip(nodes, advisories, strict=True):
        for advisory in ids:
            parent[find("advisory:" + advisory)] = find(node)
    first: dict[str, str] = {}
    for node in sorted(set(nodes)):
        first.setdefault(find(node), node.removeprefix("repo:"))
    return [first[find(node)] for node in nodes]


def fraction(key: str, salt: str = "") -> float:
    """Stable value in [0, 1) for a group key."""
    return int(hashlib.sha256((salt + key).encode()).hexdigest()[:8], 16) / 2**32


def tuned_repos() -> set[str]:
    """Repos whose fixes were read while writing detection rules; never held out."""
    path = ds.ROOT / "eval" / "cve_detect" / "split.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    return {r["repo"].lower() for r in rows if r["split"] == "dev"}


def held_out(data: Data) -> np.ndarray:
    """Per group: in the 15% test share and not tuned on."""
    share = np.array([fraction(k) >= 0.85 for k in data.groups])
    out: np.ndarray = share & ~data.tuned
    return out


def run_repos(data: Data) -> dict[str, list[str]]:
    """The repositories of each split, for the record."""
    held = held_out(data)
    return {
        split: sorted(
            r for group, names in enumerate(data.repos) if held[group] == is_test for r in names
        )
        for split, is_test in (("train", False), ("test", True))
    }


def load(work: Path) -> Data:
    """Read every ``features/*.json`` + ``.npz`` into dense matrices."""
    metas = [json.loads(p.read_text()) for p in sorted((work / "features").glob("*.json"))]
    metas = [m for m in metas if m["samples"]]
    keys = repo_groups(
        [m["repo"] for m in metas],
        [[a for s in m["samples"] for a in s["advisories"]] for m in metas],
    )
    groups = sorted(set(keys))
    names = sorted({name for m in metas for name in m["features"]})
    column = {n: i for i, n in enumerate(names)}
    files = [work / "features" / f"{m['repo'].replace('/', '__')}.npz" for m in metas]
    rows = posts = 0
    for meta, path in zip(metas, files, strict=True):
        with np.load(path) as z:
            rows += sum(len(z[f"noisy{i}"]) for i in range(len(meta["samples"])))
            posts += sum(len(z[f"pre{i}"]) for i in range(len(meta["samples"])))
    x = np.zeros((rows, len(names)), np.float32)
    x_post = np.zeros((posts, len(names)), np.float32)
    noisy, clean = np.zeros(rows, np.int8), np.zeros(rows, np.int8)
    single, group = np.zeros(rows, bool), np.zeros(rows, np.int32)
    pre = np.zeros(posts, np.int64)
    at = post_at = 0
    for meta, key, path in zip(metas, keys, files, strict=True):
        remap = np.array([column[n] for n in meta["features"]], np.int64)
        with np.load(path) as z:
            for i, sample in enumerate(meta["samples"]):
                n, p = len(z[f"noisy{i}"]), len(z[f"pre{i}"])
                for matrix, offset, packed in (
                    (x, at, z[f"x{i}"]),
                    (x_post, post_at, z[f"post{i}"]),
                ):
                    r, c, v = packed.T
                    matrix[offset + r.astype(np.int64), remap[c.astype(np.int64)]] = v
                noisy[at : at + n], clean[at : at + n] = z[f"noisy{i}"], z[f"clean{i}"]
                single[at : at + n] = sample["single"]
                group[at : at + n] = groups.index(key)
                pre[post_at : post_at + p] = at + z[f"pre{i}"]
                at, post_at = at + n, post_at + p
    seen = tuned_repos()
    tuned = np.zeros(len(groups), bool)
    repos: list[list[str]] = [[] for _ in groups]
    for meta, key in zip(metas, keys, strict=True):
        repos[groups.index(key)].append(meta["repo"])
        tuned[groups.index(key)] |= meta["repo"].lower() in seen
    return Data(names, x, noisy, clean, single, group, groups, x_post, pre, tuned, repos)


# ── model ───────────────────────────────────────────


def _sigmoid(z: np.ndarray) -> np.ndarray:
    out: np.ndarray = 1.0 / (1.0 + np.exp(-np.clip(z, -35.0, 35.0)))
    return out


class Linear(NamedTuple):
    """Logistic regression on standardised columns."""

    columns: np.ndarray
    mean: np.ndarray
    scale: np.ndarray
    coef: np.ndarray
    intercept: float

    def score(self, x: np.ndarray) -> np.ndarray:
        """Log-odds of each row."""
        out = np.empty(len(x))
        for at in range(0, len(x), CHUNK):
            z = (x[at : at + CHUNK][:, self.columns] - self.mean) / self.scale
            out[at : at + CHUNK] = z @ self.coef + self.intercept
        return out


def fit_logistic(
    x: np.ndarray, y: np.ndarray, rows: np.ndarray, columns: np.ndarray, l2: float
) -> Linear:
    """Newton's method with step halving, over chunks of ``x[rows]``. Intercept unpenalised."""
    total, squares = np.zeros(len(columns)), np.zeros(len(columns))
    for at in range(0, len(rows), CHUNK):
        part = x[rows[at : at + CHUNK]][:, columns].astype(np.float64)
        total += part.sum(0)
        squares += (part**2).sum(0)
    mean = total / len(rows)
    scale = np.sqrt(np.maximum(squares / len(rows) - mean**2, 0.0))
    scale[scale < 1e-9] = 1.0
    target = y[rows].astype(np.float64)
    penalty = np.r_[np.full(len(columns), l2), 0.0]

    def chunks() -> Any:
        for at in range(0, len(rows), CHUNK):
            z = (x[rows[at : at + CHUNK]][:, columns] - mean) / scale
            yield np.c_[z, np.ones(len(z))], target[at : at + CHUNK]

    def loss(w: np.ndarray) -> float:
        value = 0.5 * float(penalty @ w**2)
        for a, t in chunks():
            z = a @ w
            value += float(np.sum(np.logaddexp(0.0, z) - t * z))
        return value

    w = np.zeros(len(columns) + 1)
    rate = min(max(target.mean(), 1e-6), 1 - 1e-6)
    w[-1] = np.log(rate / (1 - rate))
    best = loss(w)
    for _ in range(50):
        gradient, hessian = penalty * w, np.diag(penalty + 1e-9)
        for a, t in chunks():
            p = _sigmoid(a @ w)
            gradient += a.T @ (p - t)
            hessian += (a * (p * (1 - p))[:, None]).T @ a
        step = np.linalg.solve(hessian, gradient)
        size = 1.0
        while (value := loss(w - size * step)) > best and size > 1e-4:
            size /= 2
        if value > best:
            break
        w, gain, best = w - size * step, best - value, value
        if gain < 1e-7 * max(best, 1.0):
            break
    return Linear(columns, mean, scale, w[:-1], float(w[-1]))


def isotonic(score: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pool adjacent violators: (score knots, non-decreasing probability) for ``np.interp``."""
    values, inverse = np.unique(score, return_inverse=True)
    weight = np.bincount(inverse).astype(float)
    total = np.bincount(inverse, weights=y.astype(float))
    blocks: list[list[float]] = []  # [positives, count, lowest score, highest score]
    for v, t, w in zip(values, total, weight, strict=True):
        blocks.append([t, w, v, v])
        while len(blocks) > 1 and blocks[-2][0] * blocks[-1][1] >= blocks[-1][0] * blocks[-2][1]:
            t2, w2, _, high = blocks.pop()
            blocks[-1][0] += t2
            blocks[-1][1] += w2
            blocks[-1][3] = high
    knots = np.array([x for b in blocks for x in (b[2], b[3])])
    probability = np.array([p for b in blocks for p in [b[0] / b[1]] * 2])
    return knots, probability


def train_model(data: Data, rows: np.ndarray, columns: np.ndarray) -> tuple[Linear, np.ndarray]:
    """Pick L2 by repo-group CV; returns (model refit on all rows, out-of-fold scores)."""
    y = data.clean == 1
    fold = np.array([int(fraction(k, "fold:") * FOLDS) for k in data.groups])[data.group[rows]]
    best: tuple[float, float, np.ndarray] | None = None
    for l2 in L2_GRID:
        out_of_fold = np.zeros(len(rows))
        for k in range(FOLDS):
            model = fit_logistic(data.x, y, rows[fold != k], columns, l2)
            out_of_fold[fold == k] = model.score(data.x[rows[fold == k]])
        p = np.clip(_sigmoid(out_of_fold), 1e-12, 1 - 1e-12)
        log_loss = float(-np.mean(np.where(y[rows], np.log(p), np.log(1 - p))))
        print(f"  l2={l2:g}: cv log loss {log_loss:.6f}", flush=True)
        if best is None or log_loss < best[0]:
            best = (log_loss, l2, out_of_fold)
    assert best
    return fit_logistic(data.x, y, rows, columns, best[1]), best[2]


# ── metrics ─────────────────────────────────────────


def auc(y: np.ndarray, s: np.ndarray) -> float:
    """Tie-aware ROC AUC (0.5 when one class only)."""
    pos = y > 0.5
    if pos.all() or not pos.any():
        return 0.5
    _, inverse, counts = np.unique(s, return_inverse=True, return_counts=True)
    ranks = (np.cumsum(counts) - (counts - 1) / 2)[inverse]
    n = float(pos.sum())
    return float((ranks[pos].sum() - n * (n + 1) / 2) / (n * (len(y) - n)))


def average_precision(y: np.ndarray, s: np.ndarray) -> float:
    """PR AUC (step-wise average precision), tied scores taken together."""
    if not (y > 0.5).any():
        return 0.0
    _, inverse = np.unique(-s, return_inverse=True)
    tp = np.cumsum(np.bincount(inverse, weights=(y > 0.5)))
    n = np.cumsum(np.bincount(inverse))
    return float((np.diff(tp, prepend=0) * tp / n).sum() / tp[-1])


METRICS: dict[str, Callable[[np.ndarray, np.ndarray], float]] = {
    "roc_auc": auc,
    "pr_auc": average_precision,
}


def intervals(
    draw: Callable[[np.ndarray], dict[str, float]], cluster: np.ndarray, rounds: int
) -> dict[str, list[float]]:
    """95% interval of each value of ``draw(row indices)``, resampling whole clusters."""
    order = np.argsort(cluster, kind="stable")
    members = np.split(order, np.flatnonzero(np.diff(cluster[order])) + 1)
    rng = np.random.default_rng(0)
    values: dict[str, list[float]] = {}
    for _ in range(rounds):
        idx = np.concatenate([members[i] for i in rng.integers(len(members), size=len(members))])
        for name, value in draw(idx).items():
            values.setdefault(name, []).append(value)
    return {n: [float(q) for q in np.quantile(v, [0.025, 0.975])] for n, v in values.items()}


def ranking(
    y: np.ndarray, scores: dict[str, np.ndarray], cluster: np.ndarray, rounds: int
) -> dict[str, Any]:
    """ROC/PR-AUC of each scorer, and paired intervals of ``fusion`` minus each baseline."""
    point = {n: {m: fn(y, s) for m, fn in METRICS.items()} for n, s in scores.items()}

    def draw(idx: np.ndarray) -> dict[str, float]:
        got = {
            f"{n}|{m}": fn(y[idx], s[idx]) for n, s in scores.items() for m, fn in METRICS.items()
        }
        for base in (n for n in scores if n != "fusion"):
            for m in METRICS:
                got[f"fusion - {base}|{m}"] = got[f"fusion|{m}"] - got[f"{base}|{m}"]
        return got

    ci: dict[str, dict[str, list[float]]] = {}
    for key, value in intervals(draw, cluster, rounds).items():
        name, metric = key.split("|")
        ci.setdefault(name, {})[metric] = value
    return {"rows": len(y), "positives": int(y.sum()), "scores": point, "ci95": ci}


def by_size(y: np.ndarray, scores: dict[str, np.ndarray], size: np.ndarray) -> list[dict[str, Any]]:
    """ROC-AUC inside each function-size quintile."""
    edges = np.unique(np.quantile(size, [0.2, 0.4, 0.6, 0.8]))
    bucket = np.searchsorted(edges, size, side="right")
    out = []
    for b in range(len(edges) + 1):
        m = bucket == b
        if not m.any():
            continue
        out.append(
            {
                "max_loc": int(round(float(np.expm1(size[m].max())))),
                "rows": int(m.sum()),
                "positives": int(y[m].sum()),
                "roc_auc": {n: auc(y[m], s[m]) for n, s in scores.items()},
            }
        )
    return out


def pairwise(
    pre: dict[str, np.ndarray], post: dict[str, np.ndarray], cluster: np.ndarray, rounds: int
) -> dict[str, Any]:
    """Share of fixes where the pre-fix version scores above the fixed one (ties count half)."""
    wins = {n: (pre[n] > post[n]) + 0.5 * (pre[n] == post[n]) for n in pre}
    ties = {n: float(np.mean(pre[n] == post[n])) for n in pre}
    ci = intervals(lambda i: {n: float(w[i].mean()) for n, w in wins.items()}, cluster, rounds)
    return {
        "pairs": len(cluster),
        "accuracy": {n: float(w.mean()) for n, w in wins.items()},
        "tied_share": ties,
        "ci95": ci,
    }


def ship(report: dict[str, Any]) -> bool:
    """The rule fixed in the module docstring."""
    return all(
        report[labels]["ci95"][f"fusion - {base}"][metric][0] > 0
        for labels in ("noisy", "clean")
        for base in ("rules", "logreg")
        for metric in METRICS
    )


def train(work: Path, rounds: int = 500) -> dict[str, Any]:
    """Train, evaluate on the held-out groups, write ``report.json`` and (only if it wins) the model."""
    data = load(work)
    held = held_out(data)[data.group]
    fit_rows = np.flatnonzero(~held & (data.clean >= 0))
    everything = np.arange(len(data.names))
    base = np.flatnonzero([n.startswith(BASELINE_PREFIXES) for n in data.names])
    print(f"{len(data.x)} functions, {len(data.names)} features, train rows {len(fit_rows)}")
    fusion, out_of_fold = train_model(data, fit_rows, everything)
    logreg, _ = train_model(data, fit_rows, base)
    knots, probability = isotonic(out_of_fold, data.clean[fit_rows] == 1)
    rule = data.names.index("rule")

    def scores(x: np.ndarray) -> dict[str, np.ndarray]:
        return {
            "rules": x[:, rule].astype(np.float64),
            "logreg": logreg.score(x),
            "fusion": fusion.score(x),
        }

    test = np.flatnonzero(held)
    on_test = scores(data.x[test])
    cluster = data.group[test]
    size = data.x[test, data.names.index("size:loc")]
    report: dict[str, Any] = {
        "repos": run_repos(data),
        "functions": len(data.x),
        "features": len(data.names),
        "tuned_groups_kept_out_of_test": int(
            sum(fraction(k) >= 0.85 for k in data.groups) - held_out(data).sum()
        ),
        "groups": {"train": int(len(set(data.group[~held]))), "test": int(len(set(cluster)))},
    }
    views = {
        "noisy": (np.ones(len(test), bool), data.noisy[test]),
        "clean": (data.clean[test] >= 0, data.clean[test] == 1),
        "clean_single_function": (
            (data.clean[test] >= 0) & data.single[test],
            data.clean[test] == 1,
        ),
    }
    for name, (mask, label) in views.items():
        sub = {n: s[mask] for n, s in on_test.items()}
        y = label[mask].astype(np.int8)
        report[name] = ranking(y, sub, cluster[mask], rounds)
        report[name]["by_size"] = by_size(y, sub, size[mask])
    paired = np.flatnonzero(held[data.pre])
    report["pairwise"] = pairwise(
        scores(data.x[data.pre[paired]]),
        scores(data.x_post[paired]),
        data.group[data.pre[paired]],
        rounds,
    )
    calibrated = np.interp(on_test["fusion"], knots, probability)
    clean_mask, clean_label = views["clean"]
    report["calibration"] = {
        "brier": float(np.mean((calibrated[clean_mask] - clean_label[clean_mask]) ** 2)),
        "mean_predicted": float(calibrated[clean_mask].mean()),
        "base_rate": float(clean_label[clean_mask].mean()),
        "max_probability": float(probability.max()),
    }
    report["ship"] = ship(report)
    report["top_coefficients"] = {
        data.names[fusion.columns[i]]: round(float(fusion.coef[i]), 4)
        for i in np.argsort(-np.abs(fusion.coef))[:15]
    }
    (work / "report.json").write_text(json.dumps(report, indent=1))
    if report["ship"]:
        model = {
            "features": [data.names[i] for i in fusion.columns],
            "mean": fusion.mean.tolist(),
            "scale": fusion.scale.tolist(),
            "coef": fusion.coef.tolist(),
            "intercept": fusion.intercept,
            "isotonic_score": knots.tolist(),
            "isotonic_probability": probability.tolist(),
        }
        (work / "model.json").write_text(json.dumps(model))  # plain numbers: safe to load
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("step", choices=["collect", "train"])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--repos", type=int, default=400, help="repos per ecosystem")
    ap.add_argument("--commits", type=int, default=4)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--rounds", type=int, default=500)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if a.step == "collect":
        collect(a.work, a.repos, a.commits, a.jobs)
    else:
        report = train(a.work, a.rounds)
        print(json.dumps(report, indent=1))
        print("SHIP" if report["ship"] else "DO NOT SHIP")
    return 0


if __name__ == "__main__":
    sys.exit(main())
