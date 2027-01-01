# AXIOM handoff

**Date:** 2027-01-01. **Version:** 3.2.1. Older session logs are in git history; what each release
changed is in `CHANGELOG.md`.

## What was done
3.2.1 fixes a second outside review (of 3.1.0), each finding with a test:
- `axiom/main.py`, `core/config.py`, `core/database.py`, `core/security.py`: `create_app(settings)`
  applies all of its settings. Routes depend on `security.app_settings`; the database and the services
  follow the running app through `process_settings`; two configurations cannot share a process.
- `axiom/api/auth.py`: the login limit is atomic on PostgreSQL (`database.lock_until_commit`), and an
  invited user need not be on the sign-up allowlist.
- `axiom/api/graph.py`: huge tracer counters no longer cause a 500. A `.env` cannot hide its warning.
- Tests run on the migrated SQLite schema; `set_env(DATABASE_URL=..)` reconnects the app.
- Blast radius: built method names, tables of functions, property setters and partly known types.
  `scripts/eval_blast.py --truth FILE` keeps the recorded runs, so a rescore takes seconds.

3.2.0 merged the open graph work.
- `axiom/services/value_flow.py`, `type_flow.py`: Python calls through values, properties, operators
  and overrides, as `flow` and `may` edges. Risk scores do not read them; blast radius, test
  selection and dead code do.
- `axiom/services/js_flow.py`, `js_modules.py`, `resolve_cache.py`: JavaScript and TypeScript calls
  followed through values and modules; an edit relinks only functions whose result changed. Files
  are read only inside the project root.
- `axiom/services/insights.py`, `py_names.py`: dead code reads names by Python's scoping rules.
- `POST /api/v1/analyze/save`: an editor save answers from an incremental rebuild.
- The API now commits before it answers. In 3.1.0 a client could get a 404 for a project it had
  just created.
- `scripts/eval_orphans.py`, `eval/orphans/`: dead-code recall on real functions orphaned in unseen
  repositories, with the protocol committed before the run.

## Current state
- **Public surfaces:** CLI (`axiom check | insights | deadcode | impact | serve | migrate | user |
  trace`), FastAPI server, React dashboard, VS Code extension `LokiPrathvi.axiom-intelligence`,
  GitHub Action (`axiom-action/`), `ghcr.io/prathvi9607/axiom`, Helm chart, PyPI `loki-axiom`.
- **Accuracy:** the README table is generated from `eval/` and checked by `scripts/eval_all.py --check`.
  Of 40 metrics, 12 pass, 18 are not reached, 4 are not proven, 2 are unreviewed and 4 unmeasured.
- **Weakest held-out results:** blast radius recall 0.51 and precision 0.62 (goal 0.85); JS/TS call
  recall 0.55 (goal 0.90), with immer alone at 0.16; CVE function detection 0.20 (goal 0.85).
- **Dead code:** 91% of 405 orphaned functions listed (interval 84% to 97%, so the 90% goal is not
  proven); 10 of 8,631 live functions listed, none as high.
- **Unmerged branches:**
  - `worktree-agent-a69e88ef1c1a16613`: history replay, test labelling and JUnit upload for
    calibration. Unfinished.
  - `worktree-agent-a62e30e3f41cb2db5`: dead code v2. Rejected, it measured worse than `main`.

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
- The TypeScript compiler tier was removed: 1 to 5 points of recall for running node on repo code.
- A held-out repository whose rows were read counts as a development repository from then on.
- The VS Code extension runs a workspace `.venv` only with `axiom.useWorkspaceVenv`.

## Known limits
- A JavaScript edit follows the whole JavaScript program again: 3.4 s in a project of 7,000 functions.
- An editor save that meets the snapshot being written is slow: Django p95 is 3.1 s, p50 1.1 s.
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
1. Blast radius: files without functions are not indexed, so a typed module variable there
   (`request: Request`) is unknown. Several misses in flask come from that.
2. Do the same for JS/TS calls in immer-style code (proxies and plugin tables).
3. Decide on the calibration branch: finish it or drop it.
