# AXIOM agent brief (read this once, instead of exploring the repo)

The single-page context for any agent working on AXIOM. Read it once per task. Do not re-read
files you already read, and do not Read files back after editing them.

## Token rules
- Code lookup: `mcp__codegraph__codegraph_explore` (projectPath=/home/hikigaya/Desktop/AXIOM) or
  `codegraph explore "<symbols>"`. One call returns verbatim source + call paths. Run
  `codegraph sync` after large edits. Use `sed -n A,Bp` for narrow slices, not whole-file Reads.
- Test/build output: always `| tail -30`; pytest `-q -x --no-header -p no:cacheprovider`;
  Playwright `--reporter=line`. Never print package-lock.json, coverage XML or full logs.
- Only edit files your task owns. Never stash/reset. In your own worktree branch, commit with a
  conventional message (no Co-Authored-By trailer); never push, never touch `main`.
- **Resumed agent:** your earlier context is still valid. Do not re-read the brief, re-explore, or
  re-run the full suite to "get context". Work only on the new instruction.
- **Worktrees:** codegraph indexes the MAIN checkout, not your branch. Use it for code you have not
  changed; for your own edits rely on your context or `git diff main -- <file>`. Tests:
  `PYTHONPATH=$PWD /home/hikigaya/Desktop/AXIOM/.venv/bin/python -m pytest ...`. npm gates: symlink
  `node_modules` from the main repo (`ln -s /home/hikigaya/Desktop/AXIOM/dashboard/node_modules dashboard/`).
- **Test loop:** iterate on the targeted test files only; run the full suite with coverage ONCE at
  the end. Run eval_corpus / golden / Playwright only when your change can affect them.
- Report: under 40 lines, numbers not prose, no restating the task.
- Scratch files: only under `<session scratchpad>/<your-task-name>/`; never overwrite shared files.
- Heavy or long jobs (training, benchmarks, big analyses, ollama serve, Playwright perf): run them as `systemd-run --user --scope -p MemoryMax=<N>G --unit=axiom-<task>-<name> <cmd>`. An out-of-memory kill inside the VS Code scope takes VS Code and every agent down with it.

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
- `axiom/cli.py` `axiom serve|migrate|check|analyze|insights|deadcode|impact|record|break` (`--jobs N`, `.axiom/cache`).
- `axiom/services/insights.py` (dead code, cycles + break suggestions, hotspots, clones, test impact),
  `taint.py` (sink taint), `credentials.py`, `scan_cache.py`; API `axiom/api/insights.py`.
- `axiom record -- pytest`: `axiom/recorder/axiom_calls.py` (stdlib-only pytest plugin, runs in the
  project's Python) → `.axiom/calls.json` → `services/recorded_calls.py` → `graph.observed`, read by
  the blast radius only.
- `axiom break path::func -- pytest`: `services/break_run.py` runs the tests on copies with
  `axiom/recorder/axiom_break.py`, which raises in memory. The project itself is never written.
  `POST /analyze/break` runs that CLI as a child process (`break_run.in_child`): local server only,
  with the command in `AXIOM_TEST_COMMAND`, one at a time. UI: `BreakIt.tsx`, `hooks/useBreak.ts`.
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

## Recent contracts (2026-12-31)
- `parse_file` raises `ParseError`; `PatchGenerator.generate` raises `PatchGenerationError`.
  CLI commands exit 2 listing `failed_files`; jobs report `failed_files`.
- `axiom trace [--comm] [--stop]`: root tracer via sudo, HMAC challenge-response
  (`axiom/core/tracer_protocol.py`), token file `~/.local/share/axiom/ebpf.tok` rotates per start.
  `GET /api/v1/graph/{id}/runtime`.
- SQLite = single process (startup lock file). Patch generate is serialised per file.
- Owner rule: no workarounds; root-cause fix + regression test that fails before the fix.
  A known limit gets `shortcut: <limit>, <when to upgrade>` only if the lead approved it.

## WS protocol
`/ws/{project_id}`; first frame `{"type":"auth","token"}`; events: analysis_started,
analysis_progress, health_update(version), analysis_failed, blast_radius, runtime_events.

## Commands
```bash
.venv/bin/pytest -q -x --no-header -p no:cacheprovider | tail -30   # backend tests
.venv/bin/pytest tests/e2e -m e2e -q | tail -30                       # backend e2e
.venv/bin/ruff check axiom tests && .venv/bin/black --check axiom tests && .venv/bin/mypy axiom
cd dashboard && npm run lint && npm run build && npm test && npm run test:e2e
cd vscode-extension && npm run lint && npm run compile && npm test && npm run test:e2e
axiom check . --base origin/main --format text
```
