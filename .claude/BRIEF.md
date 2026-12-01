# AXIOM agent brief (read this once, instead of exploring the repo)

The single-page context for any agent working on AXIOM. Read it once per task. Do not re-read
files you already read, and do not Read files back after editing them.

## Token rules
- Code lookup: `mcp__codegraph__codegraph_explore` (projectPath=/home/hikigaya/Desktop/AXIOM) or
  `codegraph explore "<symbols>"`. One call returns verbatim source + call paths. Run
  `codegraph sync` after large edits. Use `sed -n A,Bp` for narrow slices, not whole-file Reads.
- Test/build output: always `| tail -30`; pytest `-q -x --no-header -p no:cacheprovider`;
  Playwright `--reporter=line`. Never print package-lock.json, coverage XML or full logs.
- Only edit files your task owns. Never git commit/stash/reset unless you are the lead.

## What it is
Code-intelligence server: tree-sitter parse → call graph + risk scoring (calibrated security
signals with comments/strings masked, + capped complexity) → blast radius (who breaks upstream when a function fails) →
AST-verified security patches. Optional eBPF runtime features (Linux, separate process).
FastAPI + SQLAlchemy async (SQLite local / Postgres prod), Chroma vectors, React dashboard,
VS Code extension, `axiom check` CLI + GitHub Action.

## Layout
- `axiom/core/` config (pydantic-settings, all env vars), security (JWT RS256/HS256-dev,
  API keys `axk_`, validate_startup), database (async engine, SQLite FK pragma), websocket.
- `axiom/api/` routers: auth, projects, analysis, graph, patches, health; `deps.py`
  (`get_owned_project`, `resolve_in_project`) guards every project-scoped route.
- `axiom/services/` ast_service (parsers: py, js/jsx, ts/tsx, go, cpp, rust, java),
  gnn_service (IntentGraph, build_graph, transparent signal-based risk + risk_breakdown), predict_service (blast radius),
  patch_service (AST patches + compile gate), embed_service, vector_store, ebpf_service,
  graph_store (zlib JSON snapshots in `graph_snapshots`).
- `axiom/workers/` analysis_worker (per-project file→functions state, per-file merge,
  incremental by content hash, persists snapshots, WS events), ebpf_worker (root daemon,
  loopback only).
- `axiom/migrations/` Alembic (packaged). `axiom/ebpf/*.bpf.c`.
- `axiom/cli.py` `axiom serve|migrate|check|analyze|insights|deadcode|impact` (`--jobs N`, `.axiom/cache`).
- `axiom/services/insights.py` (dead code, cycles + break suggestions, hotspots, clones, test impact),
  `taint.py` (sink taint), `credentials.py`, `scan_cache.py`; API `axiom/api/insights.py`.
- Benchmarks: `scripts/eval_corpus.py` (accuracy on pinned real repos, `eval/corpus.yaml`) and
  `scripts/bench.py` (1-CPU + multi-core timing). Golden output guard: `tests/fixtures/golden/`
  (re-record with `AXIOM_RECORD_GOLDEN=1` only after explaining the diff).
- `dashboard/` React+Vite+Tailwind (+Playwright e2e). `vscode-extension/`. `axiom-action/`.
- `tests/unit`, `tests/integration`, `tests/e2e` (real uvicorn subprocess, marker `e2e`).

## Hard rules (from CLAUDE.md)
Async everywhere; CPU work in `run_in_executor`; type hints + docstrings; no bare except;
env only via `config.py`; no secrets in code; every schema change via Alembic; eBPF degrades
gracefully; never send raw source to non-loopback APIs (remote embedders get a source-free
descriptor); file starts with one-line purpose comment; TS strict, no `any`, Tailwind only.

## Security model
Bind 127.0.0.1 by default. Auth may be off only on loopback; non-loopback needs
`AXIOM_AUTH_REQUIRED=true` + RS256 keys (or `AXIOM_ALLOW_INSECURE=1`). Ownership checks
return 404 for foreign projects. File paths are confined to the project root.

## WS protocol
`/ws/{project_id}`; first frame `{"type":"auth","token"}`; events: analysis_started,
analysis_progress, health_update(version), analysis_failed, blast_radius, runtime_events.

## Commands
```bash
.venv/bin/pytest -q -x --no-header -p no:cacheprovider | tail -30   # backend tests
.venv/bin/pytest tests/e2e -m e2e -q | tail -30                       # backend e2e
.venv/bin/ruff check axiom tests && .venv/bin/black --check axiom tests && .venv/bin/mypy axiom
cd dashboard && npm run lint && npm run build && npm test && npm run test:e2e
cd vscode-extension && npm run compile
axiom check . --base origin/main --format text
```
