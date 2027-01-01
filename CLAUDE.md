# CLAUDE.md — AXIOM

AXIOM is a code-intelligence platform. It parses code with tree-sitter into a call graph, scores
risk from calibrated security signals, predicts the blast radius (which callers break upstream),
and proposes AST-verified patches. It has an optional eBPF runtime tracer, a FastAPI backend,
a React dashboard, a VS Code extension, the `axiom check` CLI and a GitHub Action.
Repo: https://github.com/PRATHVI9607/AXIOM. Owner: Rakshak S.

**Layout, contracts, commands and token rules are in `.claude/BRIEF.md`. Read that first,
once.** Use CodeGraph (`codegraph_explore`) before Grep/Read. Don't re-read files.

## Agents
- `axiom-reader` (haiku): search and verify, read-only.
- `axiom-builder` (sonnet): implement, edits only the files it owns.
- `axiom-reviewer` (opus): review diffs before commit/push.

Skills: ponytail for UI work and the smallest complete change; caveman for terse output.

## Critical rules — never violate
1. Never send raw source code to non-loopback APIs. Remote embedders get a source-free descriptor.
2. The eBPF tracer is a separate privileged process. Bind it to loopback only and never merge
   it into the API.
3. Never block the event loop. CPU work (parse, graph, predict, encode) goes through
   `run_in_executor`.
4. No secrets in code, config, comments or tests. Read them only through `axiom/core/config.py`.
5. Every schema change goes through an Alembic migration in `axiom/migrations/versions/`.
   Never use `create_all` in production.
6. Async SQLAlchemy 2.0 only (asyncpg / aiosqlite).
7. eBPF degrades gracefully. Without it the app runs static-only and never crashes.
8. Security defaults: bind to 127.0.0.1. A non-loopback bind needs auth, RS256 keys and
   `AXIOM_ALLOWED_ROOTS`. Foreign projects return 404. Paths are confined to the project root.

## Coding standards
- **Python 3.11+:** type hints everywhere, docstrings on public functions, no bare `except`,
  `logging.getLogger(__name__)`, Pydantic for API schemas, black + isort + ruff + mypy clean.
- **TypeScript:** strict mode, no `any`, functional React components, Tailwind only (no inline
  styles), wrap every async call in try/catch with a user-facing error.
- Every file starts with a one-line comment saying what it does.
- Make the smallest complete change. Delete dead code. Add no speculative options.

## Testing (gates)
```bash
.venv/bin/pytest --cov=axiom --cov-fail-under=91        # backend, incl. e2e + wheel
cd dashboard && npm run lint && npm test && npm run test:e2e
cd vscode-extension && npm run lint && npm run compile && npm test && npm run test:e2e  # headless VS Code
```
Every endpoint needs tests for the happy path, an auth failure and bad input. Every bug fix
needs a regression test. Every patch pattern needs unit tests, and a verified patch must
compile.

## Session protocol
- **Start:** recall memory, read `HANDOFF.md`, then tell the user where you're picking up and
  confirm before starting.
- **End:** save the session state to memory, then update `HANDOFF.md` with these sections:
  date; what was done (files and purpose); current state; how to run; tests passing; blockers;
  decisions; environment notes; first 3 steps for the next session.
- **Commits:** conventional messages with no Co-Authored-By trailer. Push to `main` only when
  all gates are green.

*CLAUDE.md for AXIOM v3.0.0 — Rakshak S*
