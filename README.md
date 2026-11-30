# AXIOM — Semantic Runtime Code Intelligence

AXIOM parses code with tree-sitter, builds a function-level call graph, scores each function's risk
from calibrated security signals (comments and strings ignored) plus capped complexity, optionally
fuses live eBPF syscall counts, and predicts the blast radius of a change (who breaks upstream if
this function fails). It also proposes AST-verified patches for seven vulnerability patterns.

There is no trained model: scores are transparent and explained per function. They are a ranking
heuristic, not taint analysis (see [ARCHITECTURE.md](ARCHITECTURE.md) section 7).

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

Only functions in files changed vs `--base` are gated; their callers' blast radius is computed on the
full repo graph. `--fail-on-new` also fails on new vulnerabilities that have a verified patch.
Test/fixture code is skipped by default; `--include-tests` opts back in, `--exclude GLOB` (repeatable) and a root `.axiomignore` skip more.
Exit codes: 0 pass, 1 gate tripped, 2 error. GitHub Action:

```yaml
- uses: actions/checkout@v4
  with: { fetch-depth: 0 }
- uses: PRATHVI9607/AXIOM/axiom-action@main
  with: { risk-threshold: "0.7", upload-sarif: "true" }
```

## Components

| Piece | Where |
|---|---|
| Backend (FastAPI, WebSocket, SQLAlchemy async, Alembic) | `axiom/` |
| Dashboard (React, Vite, Tailwind) | `dashboard/` — `cd dashboard && npm ci && npm run dev` (port 3000) |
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

## Development

```bash
pip install -e ".[dev]"
make lint && make test          # ruff, black, isort, mypy; pytest with an 80% coverage gate
pytest tests/e2e -m e2e         # real uvicorn subprocess, SQLite
```

More: [SETUP.md](SETUP.md) (running it), [PRODUCTION.md](PRODUCTION.md) (deploying),
[PUBLISHING.md](PUBLISHING.md) (releasing), [ARCHITECTURE.md](ARCHITECTURE.md).
