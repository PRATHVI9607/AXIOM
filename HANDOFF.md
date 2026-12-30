# AXIOM handoff

**Date:** 2026-12-11. **Version:** 2.1.3 (GitHub Release, Docker image, PyPI and Marketplace publish run
from the `v2.1.3` tag). Older session logs are in git history.

## Current state
- **Public surfaces:**
  - **CLI:** `axiom check | insights | deadcode | impact | serve | migrate`
  - **Server:** FastAPI backend plus the React dashboard (`dashboard/`, dev server on
    http://localhost:5173)
  - **VS Code extension:** `LokiPrathvi.axiom-intelligence`
  - **GitHub Action** (`axiom-action/`)
  - **Docker / Helm:** `ghcr.io/prathvi9607/axiom:<version>`
- **Accuracy** (`scripts/eval_corpus.py`, ground truth in `eval/corpus.yaml`): across 5
  deliberately vulnerable apps (DSVW, dvna, Vulnerable-Flask-App, PyGoat, NodeGoat), recall is
  1.00 and precision 0.85. There are 0 gate findings on click, requests and express.
- **Speed:**
  - Django (about 940 files scanned by default), laptop in performance mode: 3.4 s on 1 CPU,
    11.5 s with `--include-tests`, 1.8 s with `--jobs 8` (1.6 s on a cached re-run).
  - In "quiet" power mode the CPU sits at 0.9 GHz and every time is about 4× slower. Check
    `/sys/firmware/acpi/platform_profile` before benchmarking.
  - `--jobs N` adds multi-core, and `.axiom/cache` skips unchanged files.
- **Review status:** a full Opus review on 2026-12-10 covered backend/security, the analysis
  engine, and the UI/extension/docs. Every CRITICAL, HIGH and MEDIUM finding is fixed with a
  regression test. See CHANGELOG 2.1.2.

## Optional AI/ML features (2026-12-11)
All are off by default, so default output is byte-identical (golden test, eval corpus unchanged).

| Switch | What it adds |
|---|---|
| `AXIOM_EMBED_PROVIDER=ollama` (default) | Neural embeddings via local Ollama `nomic-embed-text` (`/api/embed` batches). Similar functions panel + `GET /graph/{pid}/function/{fid}/similar`. |
| `AXIOM_SEMANTIC_EDGES=true` | `SEMANTICALLY_SIMILAR` edges (cosine ≥ 0.9) |
| eBPF tracer running (root, loopback, token) | `TOUCHES_SAME_FILE` / `SHARES_SYSCALL_PATTERN` edges from per-process open paths + syscall histograms |
| `AXIOM_CROSS_FILE_TAINT=true` | One-hop imported helper sinks + `DATA_FLOWS_TO` edges |
| `AXIOM_LLM_PATCHES=true` | `qwen2.5-coder:7b` via loopback Ollama for findings the templates can't patch; verified only with a passing property check |
| `AXIOM_PROPERTY_CHECKS=true` | Differential hypothesis run of original vs patched pure functions in a restricted subprocess. Executes analysed repo code; single-user local only (skipped when auth is required) |
| `AXIOM_GNN_WEIGHTS=path` | `features["gnn_risk"]` from `axiom/ml` RiskGNN; train with `scripts/train_gnn.py` |

Verified live on this laptop:
- eBPF tracer as root produced both runtime edge types.
- nomic embeddings gave sensible similar functions (757 semantic edges on the AXIOM repo).
- qwen2.5-coder produced patches.
- Cross-file data flow left the eval corpus and Django unchanged.
- First GNN run (7 s, CPU): val AUC 0.59, precision 0.08 at recall 1.00, against the rule score's 0.94/0.43. Needs more labelled data before its weights are useful; no checkpoint is configured.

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

## Tests (all green on 2026-12-10)
```bash
.venv/bin/pytest --cov=axiom --cov-fail-under=80                     # ~590 tests, 91.5% coverage
cd dashboard && npm run lint && npm test && npm run test:e2e         # 24 unit + 28 e2e
AXIOM_E2E_BASE_URL=http://127.0.0.1:8765 npx playwright test e2e/real-backend.spec.ts   # needs a live server
cd vscode-extension && npm run compile && npm test                   # 15 tests
.venv/bin/python scripts/eval_corpus.py --cache /tmp/claude-1000/corpus                 # accuracy gate
```
- **Postgres:**
  `docker run --network host -e PGPORT=55433 -e POSTGRES_USER=axiom -e POSTGRES_PASSWORD=pw -e POSTGRES_DB=axiom_test postgres:16-alpine`,
  then `AXIOM_TEST_DATABASE_URL=postgresql+asyncpg://axiom:pw@127.0.0.1:55433/axiom_test pytest tests/integration`.
  Docker port mapping resets connections on this machine, so use `--network host`.

## Releasing
1. Bump the version in `pyproject.toml`, `axiom/__init__.py`, both `package.json` files, the Helm
   chart and `PRODUCTION.md`.
2. Date the `CHANGELOG.md` section.
3. Push and wait for CI.
4. `git tag -a vX.Y.Z -m ... && git push origin vX.Y.Z`. `release.yml` then publishes the GitHub
   Release, the GHCR image and the Marketplace extension (trusted publishing, environment
   `marketplace`).
5. PyPI is off until a pypi.org trusted publisher exists and the repo variable
   `PYPI_PUBLISH=true` is set.

## Decisions
- Ground truth is labelled from each app's docs and code, never from AXIOM's output. Honest misses
  beat corpus tuning.
- Placeholder secrets (`"your-secret-key-here"`) are not reported, on purpose.
- XSS is 0.75 (it fails the gate). Open redirect is 0.6 (reported, does not fail).
- A Python bare call with no import and no same-file definition does not link across files.
- Security-sensitive settings (bind, auth, allowed hosts/roots, JWT keys) come only from the real
  environment, never `.env`.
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

## Environment notes
- The benchmark corpus lives in `/tmp/claude-1000/corpus` and is wiped on reboot. Re-run
  `eval_corpus.py` to re-clone it, and `git clone --depth 1 https://github.com/django/django`
  into it.
- Timing tests are sensitive to machine load (k3s, VS Code, etc.). The limits carry headroom.

## Next session: first 3 steps
1. Check the `v2.1.3` release run and the Marketplace listing.
2. Optional: enable PyPI trusted publishing.
3. Optional accuracy work: Koa/Fastify request objects, jinja2 `Template(user)`, cross-file
   taint for one hop.
