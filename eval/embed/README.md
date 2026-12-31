<!-- Retrieval benchmark behind the default embedding model. -->
# Embedding retrieval benchmark

**This is a proxy for natural-language search, not a measure of it.** The query is a docstring's first
sentence and the target is that function with its docstring removed. Real questions are vaguer and use
other words than the author did, and undocumented code is not sampled. Use the numbers to compare
models, not to predict how often a search succeeds.

```bash
ollama pull nomic-embed-text qwen3-embedding:0.6b embeddinggemma  # one at a time
PYTHONPATH=$PWD python scripts/eval_embed.py   # writes eval/embed/results.json
```

- Pool: every function in the package (`django/`, `click` and `requests` `src/`, `axiom/`), pinned commits.
- Pairs: docstrings of 8 words or more; shared first sentences and sentences repeated in a comment are dropped.
- Text embedded: exactly `Embedder.build_input`. *Source* is what a loopback Ollama gets (the default);
  *descriptor* is the source-free text a remote provider gets. OpenAI is not benchmarked.
- Vectors are cached in `~/.cache/axiom-eval/embed-vectors`, so an aborted run resumes.
- Total pairs: 3070 (django 2379 of 9645, click 197 of 546, requests 108 of 248, AXIOM 386 of 663).

## Source mode

| system | MRR@10 [95% CI] | R@1 | R@10 | django | click | requests | AXIOM |
|---|---|---|---|---|---|---|---|
| nomic-embed-text, no prefix (previous production) | 0.484 [0.469, 0.499] | 0.369 | 0.738 | 0.470 | 0.555 | 0.674 | 0.485 |
| nomic-embed-text | 0.503 [0.487, 0.517] | 0.382 | 0.753 | 0.489 | 0.567 | 0.705 | 0.497 |
| **qwen3-embedding:0.6b** (new default) | 0.676 [0.662, 0.689] | 0.563 | 0.887 | 0.652 | 0.742 | 0.857 | 0.736 |
| embeddinggemma | 0.470 [0.456, 0.485] | 0.355 | 0.728 | 0.439 | 0.507 | 0.697 | 0.580 |
| hash fallback | 0.143 [0.132, 0.154] | 0.099 | 0.264 | 0.124 | 0.182 | 0.270 | 0.206 |
| BM25 (non-ML baseline) | 0.323 [0.310, 0.337] | 0.225 | 0.543 | 0.296 | 0.330 | 0.442 | 0.455 |

## Descriptor mode

| system | MRR@10 [95% CI] | R@1 | R@10 | django | click | requests | AXIOM |
|---|---|---|---|---|---|---|---|
| nomic-embed-text, no prefix (previous production) | 0.418 [0.403, 0.433] | 0.315 | 0.661 | 0.410 | 0.480 | 0.639 | 0.379 |
| nomic-embed-text | 0.429 [0.413, 0.444] | 0.320 | 0.670 | 0.421 | 0.463 | 0.663 | 0.395 |
| **qwen3-embedding:0.6b** (new default) | 0.573 [0.558, 0.588] | 0.447 | 0.830 | 0.562 | 0.631 | 0.805 | 0.550 |
| embeddinggemma | 0.616 [0.602, 0.631] | 0.496 | 0.858 | 0.611 | 0.642 | 0.803 | 0.586 |
| hash fallback | 0.103 [0.094, 0.112] | 0.061 | 0.203 | 0.088 | 0.184 | 0.204 | 0.123 |
| BM25 (non-ML baseline) | 0.251 [0.238, 0.265] | 0.165 | 0.456 | 0.235 | 0.234 | 0.390 | 0.320 |

The last four columns are MRR@10 per repository.

## Hybrid ranking and rerankers

What search does now (`axiom/services/search.py`), source mode, same 3,070 pairs:

| ranking | MRR@10 [95% CI] | R@1 | R@10 [95% CI] |
|---|---|---|---|
| qwen3 alone (before) | 0.676 [0.662, 0.689] | 0.563 | 0.887 [0.876, 0.897] |
| **qwen3 + BM25, fused below the best hit** | 0.678 [0.663, 0.692] | 0.563 | 0.891 [0.879, 0.902] |
| **BM25, no model** (before: hash vectors, 0.143 / 0.264) | 0.386 [0.371, 0.401] | 0.289 | 0.604 [0.588, 0.621] |

The gain over qwen3 alone is small: paired MRR +0.002 [0.0006, 0.0034], R@10 +0.004 [0.0003, 0.008],
R@1 unchanged. **R@10 does not reach 0.90 at the lower bound.** Fusion constants were picked on these
pairs; picking them with one repository held out each time gave nearly the same ones for every
repository. Plain rank fusion (BM25 free to take the first place) lost 0.009 R@1, so the best embedding
hit stays first; that rule too was chosen on these pairs.

Without a model, BM25 costs 0.08 s (p95 0.14 s) per search over 9,645 django functions on one CPU
core, plus 0.9 s to tokenise on the first search.

**No reranker is shipped.** Budget: p50 1 s, p95 2 s per search on CPU. Each was run on a fixed random
subsample of the pairs, over the top candidates of the hybrid ranking; changes are paired, against
hybrid on the same queries. Latency was measured on a loaded 12-thread machine.

| reranker | candidates, queries | p50 / p95 | MRR change | R@10 change |
|---|---|---|---|---|
| ms-marco-MiniLM-L-6 (int8) | 10, 400 | 0.42 / 0.58 s | -0.105 [-0.137, -0.072] | +0.000 |
| ms-marco-MiniLM-L-6 (int8) | 30, 156 | 1.90 / 2.14 s | -0.165 [-0.222, -0.109] | -0.077 [-0.135, -0.026] |
| bge-reranker-base (int8) | 10, 196 | 2.45 / 3.03 s | -0.125 [-0.174, -0.074] | +0.000 |
| Qwen3-Reranker-0.6B (Ollama, GPU) | 30 | about 10 s | not measured in full | not measured in full |

Fusing a cross-encoder's order with the hybrid order still lost MRR (about -0.02 to -0.04).

## Cost

Seconds per 1000 django functions, one request per function as the analysis worker sends them, source text,
on an RTX 2050 while other work was running. Compare the ratios, not the absolute values.

| system | s / 1k functions |
|---|---|
| nomic-embed-text | 96.03 |
| qwen3-embedding:0.6b | 144.98 |
| embeddinggemma | 102.25 |
| hash | 0.23 |

## Decision

`qwen3-embedding:0.6b` is the default. In source mode it beats the previous production setup by +0.192
MRR@10 (paired bootstrap 95% CI [+0.178, +0.205]) and leads on all four repositories
at 1.5x the time of nomic.
For a remote Ollama (descriptor mode) `embeddinggemma` scores higher; set `AXIOM_OLLAMA_MODEL` there.
It is not the default because it ranks below nomic on full source, the normal setup.

## Why there are no similarity edges

`SEMANTICALLY_SIMILAR` graph edges (embedding neighbours above a cosine cut-off) were removed. Measured
against the near-clone pairs of `insights.clones` (identical, or shingle Jaccard 0.85 or more) on the repos
above, with a cut-off fitted per model for the best F1 and `click` held out of the fit:

| model | input | precision | recall | precision on `click` |
|---|---|---|---|---|
| qwen3-embedding:0.6b | source | 0.17 | 0.22 | 0.33 |
| qwen3-embedding:0.6b | descriptor | 0.12 | 0.25 | 0.19 |
| nomic-embed-text | source | 0.41 | 0.18 | 0.75 (4 edges) |
| embeddinggemma | source | 0.26 | 0.26 | 0.46 |

No cut-off reached precision 0.9. Embeddings place related code as close as near-copies, so the edges could
not tell the two apart. Finding variants of a function is a job for clone detection, not for this index.
Embeddings stay where ranking is what matters: code search and the "related functions" list.
