# CVE detection recall

How often `axiom check` flags the code a real advisory fix changed, in the pre-fix snapshot.

`split.json` lists 282 fix commits from OSV (PyPI and npm), split by repository into dev (169)
and test (113). Repositories linked by one advisory stay on one side. Rules were written
looking at dev misses only. `fresh.json` lists 130 more, from advisories published on or after
2026-09-01 in repositories that are in neither half.

```bash
python -I eval/cve_detect/score.py --data /tmp/cve-data --split dev --fetch \
    --clean ~/.cache/axiom-eval/{click,requests,django}
python -I eval/cve_detect/select.py fresh --osv PyPI.zip npm.zip --since 2026-09-01
```

`select.py` holds the selection and split rules and their seed (`axiom-cve-1`). `split.json`
was drawn before the script existed, from a pre-filtered OSV snapshot, so it cannot be
regenerated bit for bit; `assign_split` is the rule that split it. The fresh set postdates
2026-09-01, not the rules: the OSV snapshot (2026-12-30) is older than they are. Its repositories
were never looked at while writing them.

`--fetch` reads the pre-fix blobs of the changed files through bare git repositories. Nothing
is checked out or executed. Only the changed files are analysed, so a call edge into an
unchanged file is not visible, and recall here is a lower bound for a whole-repository run.

A hit is a finding of the advisory's CWE class at risk >= 0.5:

- **strict**: on a function the fix changed.
- **one-hop**: strict, or one non-guessed call edge away from such a function.

## Results

Against `c5510e5`. `[..]` is the bootstrap 95% interval.

| Set | Strict before | Strict after | One-hop before | One-hop after |
| --- | --- | --- | --- | --- |
| dev (169) | 0.25 [0.20, 0.32] | 0.39 [0.32, 0.47] | 0.29 [0.23, 0.36] | 0.43 [0.36, 0.51] |
| test (113) | 0.22 [0.15, 0.30] | 0.27 [0.19, 0.35] | 0.23 [0.16, 0.31] | 0.27 [0.19, 0.35] |
| fresh (130) | 0.13 [0.08, 0.19] | 0.17 [0.11, 0.23] | 0.13 [0.08, 0.19] | 0.17 [0.11, 0.23] |

No target of 0.85 or higher is met, for the whole set or with confidence for any class. The dev
gain is about three times the gain on repositories never looked at, so quote `test` or `fresh`.

| Class (strict, before to after) | dev | test | fresh |
| --- | --- | --- | --- |
| command_injection | 11 to 13 of 24 | 5 to 5 of 16 | 5 to 6 of 17 |
| xss | 5 to 7 of 23 | 5 to 5 of 16 | 2 to 3 of 20 |
| code_injection | 6 to 10 of 23 | 5 to 5 of 16 | 4 to 4 of 20 |
| path_traversal | 2 to 8 of 22 | 2 to 2 of 14 | 2 to 2 of 20 |
| ssrf | 1 to 6 of 19 | 0 to 1 of 13 | 1 to 2 of 20 |
| open_redirect | 1 to 3 of 16 | 3 to 5 of 11 | 0 to 1 of 5 |
| deserialization | 11 to 11 of 14 | 4 to 4 of 9 | 2 to 2 of 6 |
| sql_injection | 6 to 6 of 11 | 1 to 1 of 7 | 1 to 1 of 7 |
| verify_disabled | 0 to 1 of 6 | 0 to 1 of 4 | 0 to 1 of 7 |
| xxe | 0 to 1 of 4 | 0 to 1 of 3 | none |
| nosql, header, secret, ssti | 0 of 7 | 0 of 4 | 0 of 8 |

### Precision

The added and removed finding sets on the clean repositories are empty.

| Repository | Commit | Findings | per KLOC |
| --- | --- | --- | --- |
| click | `08b803c` | 0 | 0.000 |
| requests | `3c7baaa` | 0 | 0.000 |
| django | `111c0b3` | 60 | 0.357 |
| express | `43fca52` | 0 | 0.000 |
| flask | `49943b5` | 3 | 0.296 |
| nanoGPT (ML) | `3adf61e` | 6 | 4.918 |
| yolov5 (ML) | `7b9b347` | 6 | 0.381 |
| pip (archives) | `a7ab6da` | 8 | 0.052 |
| bulletproof-react (SPA) | `9506629` | 3 | 0.142 |
| AXIOM | this tree | 4 | 0.140 |

`eval_corpus` stays at 47 found, precision 0.96, recall 1.00, no noise on clean repositories.
The path-containment rule was narrowed to directory-named prefixes after it fired on django and
pip, so the clean repositories are not independent evidence for that rule.

Single-CPU instructions: django +2.0%, express +2.3% (gate 3%).

### Signals kept and deleted

A signal stays only if it adds recall and adds no clean-repository finding. Counts are the hits
lost when the rule is switched off.

| Kept | Hits | Deleted | Why |
| --- | --- | --- | --- |
| path-prefix containment | 2 | `tarfile.extractall` | no hit of its own |
| archive entry names (JS) | 2 | `torch.load` / `numpy.load` / `read_pickle` | 2 hits, fires on yolov5 |
| expression evaluators | 4 | archive entry names (Python) | no hit |
| `rejectUnauthorized: false` | 2 | TLS off (Python) | 1 hit, the same code pip vendors |
| `execAsync`, `spawn` with a shell | 3 | separate XML entity signal | folded into `xxe` |
| Python HTTP client objects, Vue `innerHTML:` | 2 | | |

`tarfile.extractall` and `torch.load` defaults are therefore not modelled. An lxml parser with
default options is reported one band down, without reading the installed lxml version.

## Why dev cases were missed

| Cause | Where it shows | Status |
| --- | --- | --- |
| Sink not modelled: path-prefix containment, archive entry names, `sympify`, lxml `XMLParser`, `rejectUnauthorized: false`, `HTTPConnection`, `HTTPFound`, `writeHead` / browser redirects, Vue `innerHTML:` | path, deserialization, code, xxe, TLS, ssrf, redirect | modelled |
| Source not modelled: NestJS `@Query`, `request.raw.url`, Hono, Tornado `get_argument`, template-tag parameters | ssrf, redirect, xss | modelled |
| Taint lost: multi-line object literals, TypeScript annotations, `import requests as x`, a caller one or two JS calls up, `self.method(url)` | ssrf, redirect | fixed |
| The sink is a library API handed a parameter (`def fetch(url): requests.get(url)`), with no request object in sight | ssrf, path, code | not reported: every API client looks like this |
| Library parsing and normalisation bugs (URL parsers, sanitisers, header joining, template compilers, code generators) | redirect, xss, code | no sink to match |
| Missing check or wrong logic: nonce or signature validation, trust anchors, allow-lists, permissions | verify_disabled, ssrf | not a static pattern |
| HTML built in a JS library from its own properties (SVG export, cell renderers) | xss | would need a template-literal rule; too noisy to add blind |
| The fix is in build, config or version files, or the other half of the repository | all | unreachable |
| Protocol input that is not an HTTP request (FTP commands, MCP arguments after parsing) | ssrf, command | no source model |

## What static rules will not reach

0.85 per class is not attained for `ssrf`, `open_redirect`, `xss`, `path_traversal` or
`verify_disabled` on this data. Most remaining misses are library code whose input is
untrusted only because of how the application uses it, or a validation that exists but is
wrong. Flagging every parameter that reaches a sink would raise recall and make the tool
useless on real repositories. `verify_disabled` (CWE-295) advisories are mostly about
signature and certificate logic, not a `verify=False` switch.

## Neuro-symbolic layers: 0.90 not reached

Prototypes of the planned layers, run with local models. None raised test or fresh recall, and
each added findings on clean repositories, so none is in the product.

**Ceiling.** Count a case as reached when any external call in a fixed function receives
request data, as if the specs were perfect: dev 82/169, test 41/113, fresh 31/130. Counting
public parameters of library functions as sources too: dev 146/169, test 96/113, fresh 100/130
(0.77). That ignores the weakness class, so no spec source gets past it on this data.

**Spec inference (IRIS), `qwen2.5-coder:7b`.** 658 of 4076 APIs labelled (23 sinks, 88
sanitizers), about 17 s each under memory pressure. All 645 request-fed APIs are covered.

| Sources | dev | test | fresh | New clean findings |
| --- | --- | --- | --- | --- |
| request data | 67/169 | 30/113 | 22/130 | 16 |
| plus public parameters (partial: many APIs unlabelled) | 69/169 | 30/113 | 22/130 | 23 |
| without specs | 66/169 | 30/113 | 22/130 | 0 |

Arity checks and sanitizer specs were not applied.

**LLM path verifier, `qwen2.5-coder:7b`, one prompt.** Candidates judged exploitable:

| Layer | Fixed functions | Clean code |
| --- | --- | --- |
| missing-check consistency (10 and 120 candidates) | 7/10 | 24/30 |
| spec sinks with public parameters (3 and 23) | 3/3 | 20/23 |

It does not separate the two, so it cannot remove the clean findings. Asked whether a whole
function is vulnerable, it flagged 33/40 fixed and 35/40 clean ones (`qwen3.5:4b`: 18 and 15).

**Known-vulnerability clones (VUDDY).** 0 of 113 test cases and at most 1 of 130 fresh cases
resemble a dev fix function from another repository (token 8-grams, Jaccard >= 0.5).

**Fresh cases taint cannot reach (30).** By a keyword match on the lines the fix added: pattern
or allow-list change 10, other logic 9, auth or permission check 4, new rejecting validation 3,
escaping 3, none 1. No bounds checks. No bucket is large or uniform enough to be a detector.

**Not tried.** `qwen2.5-coder:14b` (needs 11 GB available, the machine had 6-7 GB), larger or
remote models, several prompts or majority voting.
