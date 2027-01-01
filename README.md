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
axiom deadcode . --min-confidence high  # only what is safe to delete
axiom impact . --base origin/main --format pytest --fail-safe   # tests to run for this change ("ALL" if unsure)
axiom search "where do we charge a card" --path .   # find functions by description (eval/embed/README.md)
```

Every section opens with what it is and what to do:

```text
== Import cycles ==
  Files that depend on each other in a loop, so a change in one can break all of them. Cut one edge to break the loop.
  cycle: a.py → b.py → a.py. Cut b.py → a.py: Move run out of a.py (or invert via a callback/interface) so b.py no longer calls it; current callers: helper
== Dead code ==
  dead (high): _old_parse in b.py:10 — nothing calls it; safe to delete.
```

`--format json|sarif` for tooling (SARIF results are level `note`). `axiom check --base REF` also prints report-only notes for dead code, cycles and duplicates in the changed files (gating covers changed lines only: functions or module statements); they never change the exit code. The same data is served at `/api/v1/insights/{project_id}` and shown on the dashboard's Insights page. Tests and example code are skipped unless you pass `--include-tests`.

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
