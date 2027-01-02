# AXIOM — Semantic Runtime Code Intelligence

AXIOM parses code with tree-sitter, builds a function-level call graph, scores each function's risk
from calibrated security signals (comments and strings ignored) plus capped complexity, optionally
fuses live eBPF syscall counts, and predicts the blast radius of a change (who breaks upstream if
this function fails). It also proposes AST-verified patches for seven vulnerability patterns.

There is no trained model: scores are transparent and explained per function. Security sinks are
taint-gated: a dangerous call counts as high risk only when request data reaches it (within a
function, plus one helper hop in the same file). See [ARCHITECTURE.md](ARCHITECTURE.md).

**Default deployment is free and local:** `axiom check` on your machine or in CI through the GitHub
Action, plus a local `axiom serve`. Docker Compose and Helm are only for shared servers.

## Quickstart

```bash
pip install loki-axiom          # distribution name; the import package and CLI are `axiom`
axiom serve                     # validates config, migrates the DB, serves 127.0.0.1:8000
```

Docs at http://127.0.0.1:8000/docs, status at `/health` and `/ready`. Default storage is a local
SQLite file; auth is off while bound to loopback (single-user local mode). Postgres is CI-tested
and multi-replica-safe (see PRODUCTION.md).

## Risk gate in CI (`axiom check`)

Offline, no server, no DB, no embeddings:

```bash
axiom check . --base origin/main --threshold 0.7            # exit 1 if a changed function is risky
axiom check . --base origin/main --format sarif > axiom.sarif
axiom check . --format github                                # ::warning annotations
```

With `--base`, only changed lines (functions or module statements) are gated. A function also counts
as changed when it reads a module-level value the change affected: one defined in its own file, or
imported from the changed file (`from conf import CMD`, `import conf` + `conf.CMD`, wildcard imports,
C includes, same-package Go and Java), including values derived from it and re-exports through files
that contain functions. Values are followed transitively, through any number of importers and
derived values. A changed line that no function or assignment accounts for, or that does not parse,
marks every name on it as changed (member names such as the
`append` of `CMDS.append` are left out unless the line does not parse). Only a change to the value's code counts, not to its comments or layout.
Files stored through a git filter (such as LFS) are gated whole. Values reached any other way (a re-export through a file with no functions,
`getattr`, runtime configuration) are not followed. Callers' blast radius is computed on the full
repo graph. `--fail-on-new` also fails on new vulnerabilities that have a verified patch.
Test/fixture code is skipped by default; `--include-tests` opts back in, `--exclude GLOB` (repeatable) and a root `.axiomignore` skip more.
Exit codes: 0 pass, 1 gate tripped, 2 error. GitHub Action:

```yaml
- uses: actions/checkout@v4
  with: { fetch-depth: 0 }
- uses: PRATHVI9607/AXIOM/axiom-action@main
  with: { risk-threshold: "0.7", upload-sarif: "true" }
```

`block-on-high-risk: "false"` only makes findings non-blocking. If AXIOM cannot run, or cannot read or
parse a file (exit 2), the job still fails: an incomplete scan must never pass.

## Code insights

Find code that is unused, tangled or duplicated, and which tests a change affects. All offline, no server or DB needed.

```bash
axiom insights .                      # dead code, call cycles, hotspots, unstable modules, duplicates
axiom deadcode . --min-confidence high  # only what nothing reaches or names
axiom impact . --base origin/main --format pytest --fail-safe   # tests to run for this change ("ALL" if unsure)
axiom search "where do we charge a card" --path .   # find functions by description (eval/embed/README.md)
```

Every section opens with what it is and what to do:

```text
== Import cycles ==
  Files that depend on each other in a loop, so a change in one can break all of them. Cut one edge to break the loop.
  cycle: a.py → b.py → a.py. Cut b.py → a.py: Move run out of a.py (or invert via a callback/interface) so b.py no longer calls it; current callers: helper
== Dead code ==
  dead candidate (high): _old_parse in b.py:10 — nothing mentions it anywhere; check, then delete.
```

`--format json|sarif` for tooling (SARIF results are level `note`). `axiom check --base REF` also prints report-only notes for dead code, cycles and duplicates in the changed files (gating covers changed lines only: functions or module statements); they never change the exit code. The same data is served at `/api/v1/insights/{project_id}` and shown on the dashboard's Insights page. Tests and example code are skipped unless you pass `--include-tests`.

### Blast radius with recorded calls (Python)

The source does not show every call: names built at run time, callbacks kept by a library, plugin
tables. Your tests do run them. Record them once, and the blast radius uses what was seen:

```bash
axiom record . -- pytest        # needs pytest on Python 3.12+; takes 2 to 4 times as long as the tests
```

- It adds callers that were on the stack when a function ran.
- It drops a listed caller that ran in at least three of the same tests without ever being above the
  function. Code edited since the recording is never dropped, nor what reaches the function through it.
- The result is `.axiom/calls.json` in the project. `axiom check`, the dashboard and the VS Code
  extension read it on the next request. Record again when the code has moved on; delete the file to
  go back to the source alone.
- It holds paths, names, hashes and test numbers, no source code.

### Break it and see (Python)

Prediction lists what could break. This shows what does: AXIOM copies your project, runs your tests
on the healthy copy, then again with one function failing, and compares.

```bash
axiom break src/shop/cart.py::Cart.total -- pytest   # or src/shop/cart.py:42
```

The dashboard has the same as a **Break it** button on every Python function, with the result in red
on the graph, and VS Code has **AXIOM: Break This Function**. Both run your tests, so they are off
until you say how: start the server with `AXIOM_TEST_COMMAND=".venv/bin/pytest" axiom serve`, or set
`axiom.testCommand` in VS Code. A request can never choose the command, and a server with sign-in
refuses.

- **Breaks with it (seen)**: the failure came out of these functions.
- **Calls it and copes (seen)**: they were waiting for it and handled the failure.
- **May break**: predicted, but no test showed it.

Your files are not changed: every run gets a new temporary copy, and the failure is raised in memory.
The copy is not a security sandbox. Your tests can still reach a database or the network, as they
always do. Only what your tests run can be seen, and the failure is an exception, not a wrong value.
Needs pytest on Python 3.12+.

### Test selection with coverage (Python)

`axiom impact` selects tests from the call graph. With per-test coverage it also adds every test
that ran the changed code, including calls the graph cannot see.

```bash
pip install 'loki-axiom[coverage]' pytest-cov
# on a clean checkout: AXIOM runs your tests and records which commit they ran on
axiom impact . --record-coverage -- pytest --cov=. --cov-context=test
# ...commit or check out the change...
axiom impact . --base origin/main --format pytest --fail-safe
```

In CI, record on the main branch and cache `.coverage` and `.coverage-axiom.json`. The data is
used only if the merge base of the change is the recorded commit; otherwise selection is static
and the reason is printed. Recording is refused if the work tree changes while the tests run.
`--coverage PATH` names another data file. `POST /api/v1/insights/{id}/impact` takes
`"coverage": true` with `base`.

- Coverage only adds tests. It never removes one and never cancels "run all": a recording cannot
  show values cached by an earlier test or session fixture, subprocesses, code imported before
  coverage started, or what another test order would do.
- Tests absent from the recording (new, skipped, deselected) are always selected.
- Without `--fail-safe` (or ignoring `run_all`) the list can miss affected tests.
- Python only. No other language has a standard per-test coverage format.

## Performance

`axiom check` and `axiom insights` parse files in parallel (`--jobs N`, default `min(cpus, 8)`; `--jobs 1`
is the serial path, and output is identical either way). Per-file results are cached by content in
`.axiom/cache/v1/` under the scanned root (or `$AXIOM_CACHE_DIR`); any change to the file, the AXIOM
version or the detection rules misses the cache. `--no-cache` bypasses it; it is pruned to 200 MB.
Django (3k files): about 8 s cold on one core, about 3.5 s with a warm cache.

## Components

| Piece | Where |
|---|---|
| Backend (FastAPI, WebSocket, SQLAlchemy async, Alembic) | `axiom/` |
| Dashboard (React, Vite, Tailwind) | `dashboard/` — `cd dashboard && npm ci && npm run dev` (port 5173) |
| VS Code extension (gutter risk, sidebar, blast radius) | `vscode-extension/` — `npm ci && npm run compile`, F5 to debug |
| eBPF tracer (separate privileged process, Linux/WSL) | `axiom/ebpf/`, `axiom/workers/ebpf_worker.py` |
| Docker Compose / Helm | `docker-compose.yml`, `k8s/helm/axiom/` |

## Measured accuracy

From [eval/SUMMARY.md](eval/SUMMARY.md); regenerate both with `python scripts/eval_all.py`.
PASS needs at least 30 cases and a 95% interval wholly at or above the target. "not proven" means
the value is at or above the target but the interval or case count cannot show it; "unreviewed"
means the labels came from an AI agent and no human has checked them. Most rows use repositories
the rules were tuned on.

Targets are not reached for CVE detection, call-graph recall, code-search R@10, calibrated fusion
(not shipped), semantic clones (MT3, T4) or the LLM patch behaviour check. Do not rely on AXIOM to
find a given CVE.

<!-- accuracy:start (scripts/eval_all.py) -->
Of 42 metrics: 12 PASS, 20 not reached, 4 not proven, 2 unreviewed, 4 unmeasured.

| Metric | Value | 95% CI | n | Target | Result | Note |
|---|---|---|---|---|---|---|
| vulnerability precision (corpus) | 0.957 | 0.858-1.000 | 47 | 0.9 | not proven | tuning repos (not held-out) |
| vulnerability recall (corpus) | 1.000 | 0.932-1.000 | 53 | 0.9 | PASS | tuning repos (not held-out); see the CVE rows |
| call graph exact CALLS precision | 0.999 | 0.997-1.000 | 3519 | 0.9 | PASS | vs jedi and recorded runs; tuning repos (not held-out) |
| call graph default CALLS precision | 0.965 | 0.940-0.993 | 10354 | 0.9 | PASS | vs jedi and recorded runs; tuning repos (not held-out) |
| call graph default CALLS recall | 0.987 | 0.985-0.992 | 8538 | 0.9 | PASS | vs jedi and recorded runs; tuning repos (not held-out) |
| call graph REF precision | 0.989 | 0.978-1.000 | 964 | 0.9 | PASS | vs jedi and recorded runs; tuning repos (not held-out) |
| call graph REF recall | 0.962 | 0.948-0.979 | 991 | 0.9 | PASS | vs jedi and recorded runs; tuning repos (not held-out) |
| JS/TS call graph precision (lower bound), held-out | 0.947 | 0.723-0.971 | 7019 | 0.9 | not proven | immer, fastify (held-out); truth: calls their tests made |
| JS/TS call graph recall, held-out | 0.549 | 0.165-0.677 | 12099 | 0.9 | not reached | immer, fastify (held-out); truth: calls their tests made |
| blast radius: recall, held-out repos | 0.339 | 0.262-0.419 | 1559 | 0.85 | not reached | networkx, beets, jsonschema, paramiko with injected faults; name search: 0.374 |
| blast radius: observed precision, held-out repos | 0.699 | 0.639-0.758 | 1559 | 0.85 | not reached | networkx, beets, jsonschema, paramiko with injected faults; name search: 0.062 |
| blast radius, recorded calls: recall, held-out repos | 0.727 | 0.659-0.782 | 1559 | 0.85 | not reached | networkx, beets, jsonschema, paramiko with injected faults; name search: 0.374 |
| blast radius, recorded calls: observed precision, held-out repos | 0.705 | 0.640-0.769 | 1559 | 0.85 | not reached | networkx, beets, jsonschema, paramiko with injected faults; name search: 0.062 |
| test selection: commits with no missed test (static, fail-safe) | 1.000 | 0.954-1.000 | 79 | 0.9 | PASS | mean recall 1.000; selects 85% of the suite |
| test selection: commits with no missed test (coverage+static, fail-safe) | 1.000 | 0.954-1.000 | 79 | 0.9 | PASS | mean recall 1.000; selects 85% of the suite |
| test selection: commits with no missed test (coverage+static, listed only) | 1.000 | 0.954-1.000 | 79 | 0.9 | PASS | mean recall 1.000; selects 83% of the suite |
| dead code precision, high | - | - | 0 | 0.9 | unmeasured | 0 flagged, 0 ambiguous |
| dead code precision, medium | - | - | 0 | 0.9 | unmeasured | 0 flagged, 0 ambiguous |
| dead code precision, low | 0.000 | 0.000-0.793 | 1 | 0.9 | not reached | 1 flagged, 0 ambiguous; 0.00 if ambiguous counts as wrong |
| dead code recall, coverage snapshots (all bands) | - | - | 0 | 0.9 | unmeasured | packaging, structlog, prompt_toolkit: coverage + reference oracle |
| dead files precision (never executed) | - | - | 0 | 0.9 | unmeasured |  |
| dead code recall on orphaned functions, any band | 0.911 | 0.836-0.966 | 405 | 0.9 | not proven | 11 repos; before the last two fixes 0.916, AXIOM 3.1.0 0.840, vulture 0.822 |
| dead code: functions the tests run that are not called dead | 0.999 | 0.998-0.999 | 8631 | 0.9 | PASS | wrong: 0 high, 2 medium, 8 low; vulture 638 |
| clone spec conformance, precision | 0.985 | 0.946-1.000 | 130 | 0.9 | PASS | the oracle re-implements AXIOM's definition with an independent tokenizer |
| clone spec conformance, precision, exact | 0.974 | 0.909-1.000 | 76 | 0.9 | PASS | 76 pairs reported |
| clone spec conformance, recall | 0.778 | 0.692-0.887 | 167 | 0.9 | not reached | the oracle re-implements AXIOM's definition with an independent tokenizer |
| clone recall vs jscpd | 0.632 | 0.000-0.809 | 19 | 0.9 | not reached | independent detector |
| clone precision, hand labels | 0.925 | 0.800-1.000 | 40 | 0.9 | unreviewed | labelled by Claude, an AI agent, reading both functions; no human has reviewed them |
| clone recall, hand labels | 0.339 | 0.194-0.733 | 56 | 0.9 | unreviewed | labelled by Claude, an AI agent, reading both functions; no human has reviewed them |
| code search R@10 | 0.887 | 0.875-0.897 | 3070 | 0.9 | not reached | qwen3-embedding:0.6b; docstring-as-query proxy |
| code search MRR@10 | 0.676 | 0.662-0.689 | 3070 | 0.9 | not reached | qwen3-embedding:0.6b; docstring-as-query proxy |
| LLM patch verified (gates and benign-input property check) | 0.054 | 0.000-0.177 | 37 | 0.9 | not reached | qwen2.5-coder:7b; with one repair round; a skipped property check counts as not verified |
| LLM patch gates (compiles, finding gone, nothing new) | 0.946 | 0.823-1.000 | 37 | 0.9 | not proven | qwen2.5-coder:7b; of 57 findings not sent: 10 function already sent once (one call per function); 10 module level: no function to rewrite |
| rule risk ROC-AUC, CVE functions | 0.706 | 0.673-0.748 | 205 | 0.85 | not reached | published function-level detectors: about 0.7-0.8 |
| CVE function detected, covered CWE classes | 0.198 | 0.116-0.293 | 96 | 0.85 | not reached | 117 of 205 snapshots have no covered CWE |
| rule risk ROC-AUC, single-function fixes | 0.740 | 0.674-0.797 | 83 | 0.85 | not reached | less label noise |
| CVE function detected, single-function fixes | 0.033 | 0.000-0.167 | 30 | 0.85 | not reached | less label noise |
| calibrated fusion ROC-AUC, CVE functions, noisy labels | 0.715 | 0.652-0.791 | 833 | 0.85 | not reached | held-out repos; not shipped |
| calibrated fusion ROC-AUC, CVE functions, clean labels | 0.760 | 0.684-0.828 | 532 | 0.85 | not reached | held-out repos; not shipped |
| semantic clone recall, BigCloneBench ST3 | 0.837 | 0.785-0.882 | - | 0.9 | not reached | verifier not wired into the product |
| semantic clone recall, BigCloneBench MT3 | 0.055 | 0.042-0.070 | - | 0.9 | not reached | verifier not wired into the product |
| semantic clone recall, BigCloneBench T4 | 0.000 | - | - | 0.9 | not reached | verifier not wired into the product |
<!-- accuracy:end -->

## Security model

- Loopback by default. `axiom serve --host 0.0.0.0` refuses to start unless `AXIOM_AUTH_REQUIRED=true`
  and RS256 keys are configured (or `AXIOM_ALLOW_INSECURE=true`, never for production).
- Projects and patch targets are confined to the project root; owners only see their own projects.
- Source text never leaves the machine unless you choose `AXIOM_EMBED_PROVIDER=openai`;
  `AXIOM_AIR_GAPPED=true` blocks every non-local provider.
- eBPF runs in its own process; without it AXIOM runs static-only.

## Reading results

| Output | Meaning |
|---|---|
| Health 0-1 | Codebase-wide score (1 = low risk) |
| Function risk 0-1 | ≥0.7 high (fails `axiom check`), 0.4-0.7 medium, <0.4 low |
| Blast radius | Callers (upstream) that can fail if this function fails, with the real call path |
| Patch `verified` | The patched file compiles, the pattern is gone, and everything else is unchanged. An LLM patch must also add no finding and pass the property check: same behaviour on inputs that reach no dangerous call. It runs only where Linux Landlock is available. SQL fixes must keep the same statement. None of this proves the fix is right. Review the diff anyway. |

## Optional: eBPF runtime tracing (Linux/WSL2)

```bash
bash scripts/setup_ebpf_wsl.sh   # installs BCC (once)
axiom trace                      # separate, privileged process; asks for sudo
```

`axiom trace` needs no token setup when the API runs as the same user. Otherwise set the same
`AXIOM_EBPF_TOKEN` on both sides (real environment, not `.env`). If the tracer is down,
AXIOM runs static-only.

## Troubleshooting

- `axiom serve` exits 2: read the message. It's usually a non-loopback bind without auth or keys.
- Migration failed: check `DATABASE_URL` and that the DB is reachable, then run `axiom migrate`.
- "Nothing analyzed yet": add the project on the dashboard, or run VS Code "AXIOM: Scan workspace".
- Slow analysis without Ollama: set `AXIOM_EMBED_PROVIDER=local`.

## Development

```bash
pip install -e ".[dev,patch-checks]"
make lint && make test          # ruff, black, isort, mypy; pytest with an 80% coverage gate
pytest tests/e2e -m e2e         # real uvicorn subprocess, SQLite
```

More: [PRODUCTION.md](PRODUCTION.md) (deploying and releasing), [ARCHITECTURE.md](ARCHITECTURE.md)
(how it works), [CHANGELOG.md](CHANGELOG.md), [docs/DEMO.md](docs/DEMO.md) (demo script).
