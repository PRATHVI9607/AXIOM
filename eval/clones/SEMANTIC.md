# Semantic clones: retrieve, then verify

`axiom/services/clone_verify.py`. **Not wired into the product**: precision on real code is
**pending human labels** (`to_label.md`, shared with `eval_clones.py`; scored by
`python scripts/eval_semantic_clones.py score`).

Functions under 5 lines or 40 tokens are ignored. Candidates share names or statement subtrees
(overlap >= 0.3). A pair is verified when its syntax pq-grams (>= 0.75) and its abstracted token
order (LCS >= 0.65) both agree.

`bcb-tune` picks those two cut-offs on the dev half (most recall at a false-positive rate of at
most 0.001; dev precision 1.000 [0.999, 1.000]) and records them in `thresholds.json`; a test
holds the code to that file. The retrieval settings were compared on a dev half by hand. The split
is by content, so identical code is never on both sides (a split by id had put 698 groups of
identical sources on both). 95 % CIs resample functions.

## BigCloneBench (test half: 28,924 pairs, 9,037 functions)

Type labels and sources are the ASTNN release (`zhangj111/astnn`, `clone/data/java`).

| Recall | T1 | T2 | ST3 | MT3 | T4 |
|---|---|---|---|---|---|
| shipped (exact + 5-shingle) | 1.000 | 0.998 | 0.184 | 0.000 | 0.000 |
| candidates + verify | 0.997 | 0.998 | 0.837 [0.785, 0.882] | 0.055 [0.042, 0.070] | 0.000 |

Precision 0.999 [0.998, 1.000], false-positive rate 0.001 [0.000, 0.005]. **This says little
about real code**: BigCloneBench's non-clones are mostly off-topic, so even the loosest stage
scores near 1. MT3 and T4 are not solved.

## POJ-104 proxy (C, 2,400 programs, 24 problems)

Same problem = positive. Of 3,566 reported pairs, 0.990 [0.979, 0.997] solve the same problem;
of 684,892 lexically close cross-problem pairs almost none pass (0.000). Only 3.0 % of
same-problem pairs are found: they mostly differ in algorithm. A proxy, not a real-code claim.

## Real repositories

django, AXIOM, click, requests and PyGoat (Python) give 1,147 verified pairs beyond the 211
shipped ones (and 1,796 just below the cut-off). A first look shows many are one family
with different jobs, so the BigCloneBench precision should not be expected here. `to_label.md`
holds 150 Python pairs from them, stratified by band, shuffled among the other sample;
the bands are in
`~/.cache/axiom-eval/clones/semantic_key.json`, outside git so the labelling stays blind;
`semantic_key.sha256` pins it and `score` refuses any other. Verdicts follow the sheet's
rule: `clone`, `not` or `unsure`. `eval_clones.py --draw-labels` rewrites the sheet: delete
`semantic_key.sha256` and rerun `sheet` afterwards.

## Cost, 1 CPU

Per 10,000 functions: profiling 10 s. Candidates took 50 s and verification 32 s for 9,037
functions (395,716 pairs); both grow faster than linearly.

## Reproduce

```bash
python scripts/eval_semantic_clones.py prepare <dir with the two ASTNN files>   # needs pandas
python scripts/eval_semantic_clones.py bcb-tune <same dir>
python scripts/eval_semantic_clones.py bcb <same dir>
python scripts/eval_semantic_clones.py poj <dir with poj_test.jsonl>   # {label, code} per line
python scripts/eval_semantic_clones.py sheet <repo>... [--size 150]
```
