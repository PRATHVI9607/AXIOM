#!/usr/bin/env python3
"""Retrieval benchmark for embedding models: docstring sentence -> function (eval/embed/README.md).

Usage: PYTHONPATH=$PWD python scripts/eval_embed.py [--cache DIR] [--models M ...] [--out FILE]
Needs a running local Ollama with the models pulled.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import hashlib
import json
import math
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_corpus import checkout  # noqa: E402

from axiom.core.config import get_settings  # noqa: E402
from axiom.services import embed_service, insights  # noqa: E402
from axiom.services.ast_service import ASTParser, collect_source_files  # noqa: E402
from axiom.services.embed_service import Embedder, hash_embedding, model_prefixes  # noqa: E402
from axiom.services.gnn_service import semantic_edges  # noqa: E402
from axiom.workers.analysis_worker import EMBED_CONCURRENCY  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# name: (url, commit, package directory = the retrieval pool)
REPOS = {
    "django": ("https://github.com/django/django", "111c0b3e3219e12a39761665cc67803d34457619", "django"),
    "click": ("https://github.com/pallets/click", "08b803cf32ceb2ae6a772c62d5da42757a897d44", "src"),
    "requests": ("https://github.com/psf/requests", "3c7baaa05ab4aa49cc819ce3a819d260de19c157", "src"),
    "AXIOM": (str(ROOT), "9a4f54a", "axiom"),
}  # fmt: skip
MIN_WORDS = 8
MAX_PAIRS_PER_REPO = 3000
CURRENT = "nomic-embed-text (no prefix)"  # production before this benchmark
MODELS = ["nomic-embed-text", "qwen3-embedding:0.6b", "embeddinggemma"]
MODES = ("source", "descriptor")
TIMING_SAMPLE = 300
BATCH = 8
BOOTSTRAP = 2000
# Never used to fit a threshold, only to report it. Not django: it holds most clone pairs.
HELD_OUT = "click"


@dataclass
class Repo:
    """One corpus: the pool of functions and the (query, pool index) pairs."""

    name: str
    pool: list[Any]
    pairs: list[tuple[str, int]]


def strip_docstring(source: str) -> tuple[str, str]:
    """(source without its docstring, docstring) for one function; docstring '' if none."""
    wrapped = bool(source[:1].isspace())
    try:
        tree = ast.parse("if 1:\n" + source if wrapped else source)
    except SyntaxError:
        return source, ""
    node: Any = tree.body[0].body[0] if wrapped else tree.body[0]  # type: ignore[attr-defined]
    doc = (
        ast.get_docstring(node) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) else ""
    )
    if not doc:
        return source, ""
    expr = node.body[0]
    lines = source.split("\n")
    shift = 1 if wrapped else 0
    first, last = expr.lineno - 1 - shift, expr.end_lineno - 1 - shift
    head = lines[first].encode()[: expr.col_offset].decode()
    tail = lines[last].encode()[expr.end_col_offset :].decode()
    kept = [x for x in [head + tail] if x.strip()]
    return "\n".join(lines[:first] + kept + lines[last + 1 :]), doc


def first_sentence(doc: str) -> str:
    """The docstring's first sentence, on one line."""
    paragraph = " ".join(doc.strip().split("\n\n")[0].split())
    return re.split(r"(?<=[.!?])\s", paragraph)[0]


def _order(*key: str) -> bytes:
    return hashlib.blake2b("\0".join(key).encode(), digest_size=8).digest()


def load_repo(name: str, cache: Path) -> Repo:
    """Parse the pinned package with AXIOM's parser and build the pairs."""
    url, commit, package = REPOS[name]
    if name == "AXIOM":
        path = cache / f"axiom-{commit}"
        if not path.exists():
            path.mkdir(parents=True)
            tar = subprocess.run(
                ["git", "-C", str(ROOT), "archive", commit, package],
                check=True,
                capture_output=True,
            )
            subprocess.run(["tar", "-x", "-C", str(path)], input=tar.stdout, check=True)
    else:
        path = checkout(name, {"url": url, "commit": commit}, cache)
    parser = ASTParser()
    pool: list[Any] = []
    found: list[tuple[str, int]] = []
    for file in sorted(collect_source_files(str(path / package), ["python"])):
        for fn in parser.parse_file(file):
            fn.file_path = str(Path(file).relative_to(path))
            stripped, doc = strip_docstring(fn.source_text)
            fn.source_text = stripped
            if len(doc.split()) >= MIN_WORDS:
                query = first_sentence(doc)
                if query not in " ".join(stripped.split()):  # repeated in a comment: leaks
                    found.append((query, len(pool)))
            pool.append(fn)
    seen = Counter(q for q, _ in found)
    unique = [p for p in found if seen[p[0]] == 1]  # a shared sentence has no single target
    unique.sort(key=lambda p: _order(name, p[0]))
    return Repo(name, pool, unique[:MAX_PAIRS_PER_REPO])


def embedder_for(model: str, *, remote: bool = False) -> Embedder:
    """Production Embedder for a model; ``remote`` routes build_input to the source-free text."""
    update = {"embed_provider": "ollama", "ollama_model": model, "air_gapped": False}
    update["ollama_url"] = "http://remote.invalid:11434" if remote else "http://127.0.0.1:11434"
    return Embedder(get_settings().model_copy(update=update), use_cache=False)


async def embed(
    embedder: Embedder, texts: list[str], cache: Path, *, query: bool = False
) -> np.ndarray:
    """Unit vectors through the production client, cached on disk so an aborted run resumes."""
    out: list[np.ndarray] = []
    for i in range(0, len(texts), 256):
        chunk = texts[i : i + 256]
        model = embedder.settings.ollama_model
        key = _order(model, model_prefixes(model)[0 if query else 1], str(query), *chunk).hex()
        path = cache / f"{key}.npy"
        if not path.exists():
            vectors: list[list[float]] = []
            for j in range(0, len(chunk), BATCH):
                vectors += await _batch(embedder, chunk[j : j + BATCH], query)
            np.save(path, _unit(np.asarray(vectors, dtype=np.float32)))
        out.append(np.load(path))
    return np.vstack(out)


async def _batch(embedder: Embedder, texts: list[str], query: bool) -> list[list[float]]:
    """One request, retried: a fallback vector must never enter the benchmark."""
    for _ in range(5):
        res = await embedder.embed_batch_with_source(texts, query=query)
        if all(tag == embedder.tag for _, tag in res):
            return [v for v, _ in res]
        embedder._degraded_until = 0.0  # a loaded machine can exceed the request timeout
        await asyncio.sleep(10)
    raise RuntimeError(f"{embedder.settings.ollama_model}: provider keeps failing (see log)")


def _unit(m: np.ndarray) -> np.ndarray:
    norm = np.linalg.norm(m, axis=1, keepdims=True)
    return np.asarray(m / np.where(norm == 0, 1, norm))


async def seconds_per_1k(embedder: Embedder, texts: list[str]) -> float:
    """Wall time per 1000 functions the way the analysis worker embeds: one request each."""
    sample = sorted(texts, key=lambda t: _order("time", t))[:TIMING_SAMPLE]
    sem = asyncio.Semaphore(EMBED_CONCURRENCY)

    async def one(text: str) -> None:
        async with sem:
            _, tag = await embedder.embed_with_source(text)
            if tag != embedder.tag:
                raise RuntimeError("provider failed while timing (see log)")

    start = time.perf_counter()
    await asyncio.gather(*(one(t) for t in sample))
    return (time.perf_counter() - start) * 1000 / len(sample)


def ranks(scores: np.ndarray, targets: list[int]) -> np.ndarray:
    """1-based rank of each row's target; ties count half (no luck from pool order)."""
    hit = scores[np.arange(len(targets)), targets][:, None]
    above = (scores > hit).sum(axis=1)
    tied = (scores == hit).sum(axis=1) - 1
    return np.asarray(1 + above + tied / 2)


def bm25(docs: list[str], queries: list[str], k1: float = 1.5, b: float = 0.75) -> np.ndarray:
    """Okapi BM25 score matrix (queries x docs) over AXIOM's identifier tokens."""
    counts = [Counter(embed_service._tokens(d)) for d in docs]
    length = np.array([sum(c.values()) for c in counts], dtype=np.float32)
    norm = k1 * (1 - b + b * length / length.mean())
    postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for i, c in enumerate(counts):
        for term, tf in c.items():
            postings[term].append((i, tf))
    out = np.zeros((len(queries), len(docs)), dtype=np.float32)
    for row, query in enumerate(queries):
        for term in set(embed_service._tokens(query)):
            if not (hits := postings.get(term)):
                continue
            idx, tf = np.array(hits).T
            idf = math.log(1 + (len(docs) - len(hits) + 0.5) / (len(hits) + 0.5))
            out[row, idx] += idf * tf * (k1 + 1) / (tf + norm[idx])
    return out


def _ci(values: np.ndarray) -> list[float]:
    """Bootstrap 95% CI of the mean (fixed seed)."""
    rng = np.random.default_rng(0)
    means = [values[rng.integers(0, len(values), len(values))].mean() for _ in range(BOOTSTRAP)]
    return [round(float(x), 4) for x in np.percentile(means, [2.5, 97.5])]


def metrics(rank: np.ndarray) -> dict[str, Any]:
    """MRR@10 with CI, Recall@1 and Recall@10."""
    rr = np.where(rank <= 10, 1 / rank, 0.0)
    return {
        "pairs": len(rank),
        "mrr10": round(float(rr.mean()), 4),
        "mrr10_ci95": _ci(rr),
        "r1": round(float((rank <= 1).mean()), 4),
        "r10": round(float((rank <= 10).mean()), 4),
    }


async def system_ranks(system: str, repo: Repo, docs: list[str], cache: Path) -> np.ndarray:
    """Target ranks of one system over one repo and mode."""
    queries = [q for q, _ in repo.pairs]
    targets = [t for _, t in repo.pairs]
    if system == "bm25":
        return ranks(bm25(docs, queries), targets)
    if system == "hash":
        d = np.asarray([hash_embedding(t) for t in docs], dtype=np.float32)
        q = np.asarray([hash_embedding(t) for t in queries], dtype=np.float32)
        return ranks(q @ d.T, targets)
    prefixes = dict(embed_service.PREFIXES)
    if system == CURRENT:
        prefixes.pop("nomic-embed-text")
    with patch.dict(embed_service.PREFIXES, prefixes, clear=True):
        embedder = embedder_for(system.split(" ")[0])
        d = await embed(embedder, docs, cache)
        q = await embed(embedder, queries, cache, query=True)
        await embedder.aclose()
    return ranks(q @ d.T, targets)


async def timings(models: list[str], texts: list[str]) -> dict[str, float]:
    """Seconds per 1k functions for each model and the hash fallback, measured back to back."""
    out: dict[str, float] = {}
    for model in models:
        embedder = embedder_for(model)
        await _batch(embedder, ["warm up"], False)  # model load is not part of the cost
        out[model] = round(await seconds_per_1k(embedder, texts), 2)
        await embedder.aclose()
    start = time.perf_counter()
    for text in texts:
        hash_embedding(text)
    out["hash"] = round((time.perf_counter() - start) * 1000 / len(texts), 2)
    return out


async def run(args: argparse.Namespace) -> dict[str, Any]:
    """Benchmark every system in both modes."""
    repos = [load_repo(n, args.cache) for n in REPOS]
    vectors = args.cache / "embed-vectors"
    vectors.mkdir(exist_ok=True)
    total = sum(len(r.pairs) for r in repos)
    print(f"pairs: {total}; " + ", ".join(f"{r.name} {len(r.pairs)}/{len(r.pool)}" for r in repos))
    result: dict[str, Any] = {
        "repos": {
            r.name: {"commit": REPOS[r.name][1], "pool": len(r.pool), "pairs": len(r.pairs)}
            for r in repos
        },
        "modes": {},
    }
    for mode in ("descriptor", "source"):  # the short texts first
        texts = {
            r.name: [embedder_for("x", remote=mode == "descriptor").build_input(f) for f in r.pool]
            for r in repos
        }
        out: dict[str, Any] = result["modes"].setdefault(mode, {})
        rr: dict[str, np.ndarray] = {}
        for system in [CURRENT, *args.models, "hash", "bm25"]:
            per_repo: dict[str, Any] = {}
            all_ranks = []
            for repo in repos:
                rank = await system_ranks(system, repo, texts[repo.name], vectors)
                per_repo[repo.name] = metrics(rank)
                all_ranks.append(rank)
            pooled = np.concatenate(all_ranks)
            rr[system] = np.where(pooled <= 10, 1 / pooled, 0.0)
            out[system] = {"all": metrics(pooled), **per_repo}
            if system != CURRENT:  # paired: same queries, so the difference has its own CI
                diff = rr[system] - rr[CURRENT]
                out[system]["mrr10_minus_current"] = [round(float(diff.mean()), 4), *_ci(diff)]
            a = out[system]["all"]
            print(
                f"{mode:10} {system:30} MRR@10 {a['mrr10']:.3f} {a['mrr10_ci95']}"
                f" R@1 {a['r1']:.3f} R@10 {a['r10']:.3f}",
                flush=True,
            )
            args.out.write_text(json.dumps(result, indent=1) + "\n")  # partial results survive
    django = [embedder_for("x").build_input(f) for f in repos[0].pool]
    result["seconds_per_1k_functions"] = await timings(args.models, django)
    print("seconds per 1k functions:", result["seconds_per_1k_functions"])
    return result


def clone_universe(name: str, cache: Path) -> tuple[list[Any], set[tuple[int, int]]]:
    """Functions AXIOM's clone detector can label, and the index pairs it calls clones."""
    path = cache / (f"axiom-{REPOS[name][1]}" if name == "AXIOM" else name)
    parser = ASTParser()
    fns: list[Any] = []
    for file in sorted(collect_source_files(str(path / REPOS[name][2]), ["python"])):
        for fn in parser.parse_file(file):
            fn.file_path = str(Path(file).relative_to(path))
            fns.append(fn)
    eligible = [  # the detector's own size filter: nothing else can ever be a positive
        f
        for f in fns
        if f.end_line - f.start_line + 1 >= 5
        and len(insights._tokens(f.source_text)) >= 40
        and not insights._delegates(f)
    ]
    index = {f.id: i for i, f in enumerate(eligible)}
    positives: set[tuple[int, int]] = set()
    for group in insights.clones(eligible):
        members = sorted(index[m["function_id"]] for m in group["members"])
        positives.update((a, b) for i, a in enumerate(members) for b in members[i + 1 :])
    return eligible, positives


def score(edges: list[tuple[float, bool]], positives: int, threshold: float) -> dict[str, Any]:
    """Precision, recall and edge count of the edges at or above ``threshold``."""
    kept = [hit for sim, hit in edges if sim >= threshold]
    return {
        "precision": round(sum(kept) / len(kept), 3) if kept else None,
        "recall": round(sum(kept) / positives, 3) if positives else None,
        "edges": len(kept),
        "positives": positives,
    }


def pick_threshold(edges: list[tuple[float, bool]], positives: int) -> dict[str, Any]:
    """Lowest cosine with precision >= 0.9, else the one with the best F1."""
    sim = np.array([s for s, _ in edges])
    hit = np.array([h for _, h in edges])
    rows = []
    for t in np.arange(0.5, 0.9996, 0.0025):
        kept = sim >= t
        if not kept.any():
            break
        precision = float(hit[kept].mean())
        recall = float(hit[kept].sum() / positives)
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        rows.append(
            {
                "threshold": round(float(t), 4),
                "precision": round(precision, 3),
                "recall": round(recall, 3),
                "f1": round(f1, 3),
                "edges": int(kept.sum()),
            }
        )
    good = [r for r in rows if r["precision"] >= 0.9 and r["edges"] >= 30]
    best = good[0] if good else max(rows, key=lambda r: r["f1"])
    return {**best, "rule": "precision>=0.9" if good else "best F1"}


async def calibrate(args: argparse.Namespace) -> dict[str, Any]:
    """Per model and mode, the SIMILAR-edge threshold against MinHash clone pairs."""
    vectors = args.cache / "embed-vectors"
    vectors.mkdir(exist_ok=True)
    universes = {name: clone_universe(name, args.cache) for name in REPOS}
    positives = sum(len(p) for n, (_, p) in universes.items() if n != HELD_OUT)
    held = len(universes[HELD_OUT][1])
    print(
        "clone pairs: "
        + ", ".join(f"{n} {len(p)} of {len(f)} functions" for n, (f, p) in universes.items())
    )
    result: dict[str, Any] = {"positives": positives, "held_out": HELD_OUT}
    for mode in ("source", "descriptor"):
        for model in args.models:
            embedder = embedder_for(model)
            writer = embedder_for(model, remote=mode == "descriptor")  # text format only
            edges: list[tuple[float, bool]] = []
            unseen: list[tuple[float, bool]] = []
            for name, (fns, pairs) in universes.items():
                into = unseen if name == HELD_OUT else edges
                v = await embed(embedder, [writer.build_input(f) for f in fns], vectors)
                ids = [f"{i:06d}" for i in range(len(v))]
                for e in semantic_edges(ids, v, 0.5):  # production's top-3 rule
                    into.append((e.weight, (int(e.source), int(e.target)) in pairs))
            await embedder.aclose()
            best = pick_threshold(edges, positives)
            best["heldout"] = score(unseen, held, best["threshold"])
            result.setdefault(mode, {})[model] = best
            print(mode, model, best, flush=True)
    return result


def main() -> None:
    """Run and write the results file."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "axiom-eval")
    ap.add_argument("--models", nargs="+", default=MODELS)
    ap.add_argument("--out", type=Path, default=ROOT / "eval" / "embed" / "results.json")
    ap.add_argument("--calibrate", action="store_true", help="SIMILAR-edge thresholds only")
    args = ap.parse_args()
    if args.calibrate:
        out = ROOT / "eval" / "embed" / "thresholds.json"
        out.write_text(json.dumps(asyncio.run(calibrate(args)), indent=1) + "\n")
        return
    result = asyncio.run(run(args))
    args.out.write_text(json.dumps(result, indent=1) + "\n")


if __name__ == "__main__":
    main()
