# AXIOM handoff

**Date:** 2027-01-01. **Version:** 3.1.0. Older session logs are in git history; what each release
changed is in `CHANGELOG.md`.

## What was done
An outside review of 3.0.2 found security holes and weak tests. All of it is fixed in 3.1.0, each
with a test that failed first:
- `axiom/core/config.py`: `.env` is an allowlist of two keys.
- `axiom/api/auth.py`: verified-email linking, closed sign-up, three login limits, one email spelling.
- `axiom/core/security.py`: startup rules for proxies, several workers and weak secrets.
- `axiom/services/insights_view.py`, `coverage_select.py`: reads confined to the project root.
- `axiom/workers/analysis_worker.py`, `axiom/api/graph.py`: quadratic path split, tracer counters,
  history limit of 1.
- `axiom/main.py`: `create_app(settings)`. Migrations 0009 (emails) and 0010 (NOT NULL drift).
- Tests: real-worker API contract, schema parity, hostile `.env`, proxy and multi-worker servers,
  random order, singletons reset per test. Coverage counts branches and SQLAlchemy greenlets; the
  gate is 91% in total plus a minimum per security module (`scripts/coverage_gate.py`).

## Current state
- **Public surfaces:** CLI (`axiom check | insights | deadcode | impact | serve | migrate | user |
  trace`), FastAPI server, React dashboard, VS Code extension `LokiPrathvi.axiom-intelligence`,
  GitHub Action (`axiom-action/`), `ghcr.io/prathvi9607/axiom`, Helm chart, PyPI.
- **Accuracy:** the README table is generated from `eval/` and checked by `scripts/eval_all.py --check`.
  Most of the 0.90 targets are not reached; the table says so.
- **Unmerged work** (branches `worktree-agent-<id>`):
  - `a2e7e05e45bf47a0d` value flow: all gates passed before 3.1.0; needs a review and a rebase.
  - `a50cacff80c8f4278` incremental save in the editor: Django timing not measured.
  - `a62e30e3f41cb2db5` dead code v2; `a69e88ef1c1a16613` blast-radius misses;
    `a1b4516bac9e8a439` JS/TS resolver. All unfinished.

## Optional AI/ML features
All are off by default, so default output is byte-identical (golden test, eval corpus unchanged).

| Switch | What it adds |
|---|---|
| `AXIOM_EMBED_PROVIDER=ollama` (default) | Neural embeddings via local Ollama `qwen3-embedding:0.6b` (`/api/embed` batches). Code search, Related functions panel + `GET /graph/{pid}/function/{fid}/similar`. |
| eBPF tracer running (root, loopback, token) | `TOUCHES_SAME_FILE` / `SHARES_SYSCALL_PATTERN` edges from per-process open paths + syscall histograms |
| `AXIOM_CROSS_FILE_TAINT=true` | One-hop imported helper sinks + `DATA_FLOWS_TO` edges |
| `AXIOM_LLM_PATCHES=true` | `qwen2.5-coder:7b` via loopback Ollama for findings the templates can't patch; verified only with a passing property check |
| `AXIOM_PROPERTY_CHECKS=true` | Differential hypothesis run of original vs patched pure functions in a restricted subprocess. Executes analysed repo code; single-user local only (skipped when auth is required) |

Verified live on this laptop:
- eBPF tracer as root produced both runtime edge types.
- qwen2.5-coder produced patches.
- Cross-file data flow left the eval corpus and Django unchanged.

## How to run
```bash
.venv/bin/axiom serve                         # API on 127.0.0.1:8000 (migrates first)
cd dashboard && npm run dev                   # http://localhost:5173 → "Add project"
.venv/bin/axiom check PATH [--base origin/main]   # CI gate, exit 1 on risk >= 0.7
.venv/bin/axiom trace [--comm python]         # optional eBPF tracer (asks for sudo); --stop ends it
```
`axiom trace` trust assumption: root runs the user's (user-writable) venv and checkout, so
user-level malware would gain root at the next start. Accepted and documented, not mitigated.
Demo script: `docs/DEMO.md`.

## Tests
```bash
.venv/bin/pytest --cov=axiom --cov-report=json --cov-fail-under=91 && .venv/bin/python scripts/coverage_gate.py coverage.json
AXIOM_TEST_SEED=1 .venv/bin/pytest            # random order
cd dashboard && npm run lint && npm test && npm run test:e2e
cd vscode-extension && npm run compile && npm test
.venv/bin/python scripts/eval_corpus.py && .venv/bin/python scripts/eval_all.py --check
```
Postgres: start `postgres:16` with a database whose name contains `test`, then run
`pytest tests/integration` with `AXIOM_TEST_DATABASE_URL` and `AXIOM_TEST_POSTGRES_URL` set to it.

## Releasing
1. Bump the version in `pyproject.toml`, `axiom/__init__.py`, both `package.json` files, the Helm
   chart and `PRODUCTION.md`.
2. Date the `CHANGELOG.md` section.
3. Push and wait for CI.
4. `git tag -a vX.Y.Z -m ... && git push origin vX.Y.Z`. `release.yml` then publishes the GitHub
   Release, the GHCR image and the Marketplace extension (trusted publishing, environment
   `marketplace`). PyPI uses trusted publishing.

## Decisions
- Ground truth is labelled from each app's docs and code, never from AXIOM's output. Honest misses
  beat corpus tuning.
- Placeholder secrets (`"your-secret-key-here"`) are not reported, on purpose.
- XSS is 0.75 (it fails the gate). Open redirect is 0.6 (reported, does not fail).
- A Python bare call with no import and no same-file definition does not link across files.
- A `.env` in the working directory sets only the port and the log level; every other setting comes
  from the real environment. `tests/unit/test_dotenv_policy.py` checks each field.
- Sign-up is closed by default; accounts link only by GitHub's verified primary email.
- The VS Code extension runs a workspace `.venv` only with `axiom.useWorkspaceVenv`.

## Known limits
- Taint follows a function plus same-file helper chains up to 4 calls deep (also through
  explicit imports with `AXIOM_CROSS_FILE_TAINT=true`). JS taint knows Express/Fastify `req` and
  Koa `ctx`.
- Known misses:
  - injection stored in a database and used later
  - DOM XSS split across functions (URL read in one, HTML written in another)
  - C code the C++ grammar can't parse (`.c`/`.h` are parsed as C++)
- "Verified" patches compile and change nothing else textually. Behaviour can change
  (`md5` → `sha256`).

## Blockers
None.

## Environment notes
- BCC is only in the system Python; `axiom trace` needs a real terminal for the sudo password.
- Worktree tests: `PYTHONPATH=$PWD /home/hikigaya/Desktop/AXIOM/.venv/bin/python -m pytest`; symlink
  `node_modules` from the main checkout for the npm gates.
- Timing tests are sensitive to machine load.

## Next session: first 3 steps
1. Review, rebase and merge the value-flow branch.
2. Finish the incremental editor save and dead code v2.
3. Explain the blast-radius misses with the history replay, then fix the causes.
