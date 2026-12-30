# AXIOM handoff

**Date:** 2026-12-31 (session paused at user's request, switching accounts). **Version:** 2.1.3
released; 2.1.4 in progress on `main` (not tagged). Older session logs are in git history.

## Session 2026-12-30/31: what was done
Owner rules this session: **no workarounds, root-cause fixes only, every bug becomes a regression
test that fails before the fix.** Agent routing: haiku reads, sonnet builds (worktrees), opus
reviews before every merge.

**On `main` and pushed** (`0fe5765`):
- `8148ee7` removed the 177 MB vendored `tmp/` (PDF build deps from a collaborator merge); the IEEE
  paper PDFs moved to `docs/paper/`; `/tmp/` and `/output/` are git-ignored.
- `4074752` CI pulls Postgres from `public.ecr.aws/docker/library/postgres:16-alpine` (Docker Hub
  429s).
- `bba3a7e` **eBPF one-command + Runtime UI**: `axiom trace [--comm C] [--stop]` starts the tracer
  as a separate root process via sudo. HMAC mutual authentication with a token that rotates on
  every start (0600 file `~/.local/share/axiom/ebpf.tok`; the backend reads it itself). asyncio
  server with a 2 s deadline per connection and 64 connections max; a flood evicts the oldest
  unauthenticated connection. Replies are decoded off the event loop.
  `GET /api/v1/graph/{id}/runtime` (top paths admin-only), a dashboard Runtime panel, and a
  Settings card. Manually tested with real sudo: password prompt, ping, runtime API, `--stop` and
  Ctrl-C all clean, with no orphan root process.
- `0fe5765` **VS Code apply-patch + scan-failure honesty**: Python quick fixes preview an AXIOM
  patch as a diff and apply it only if verified and the file is unchanged (`AXIOM: Fix this
  function`).
  - Patch ids are deterministic (uuid5).
  - Stale pending rows are deleted; status resets when the diff changes.
  - accept/reject is a single `UPDATE ... RETURNING` (404 when the row is gone).
  - Per-file generate lock: a Postgres two-key advisory lock (namespace `0x415850`); a per-file
    `asyncio.Lock` on SQLite.
  - SQLite is single-process: a startup lock file, `WEB_CONCURRENCY>1` refused, Helm rejects
    replicaCount>1.
  - `PatchGenerator.generate` and `parse_file` now raise (`PatchGenerationError`, `ParseError`)
    instead of returning `[]`.
  - `check`/`insights`/`deadcode`/`impact` exit 2 and list the failed files (text, JSON, SARIF).
  - The job result and dashboard show "N files failed to parse".
  - BOM files are decoded by a shared `decode_source`.
- Gates on `0fe5765` (local): backend 92.00% cov, ruff/black/isort/mypy clean; dashboard lint,
  31 unit, 42 e2e; extension compile and tests. eval_corpus: recall 1.00, precision 0.85, clean
  noise 0 (identical to before).

**CI blocker:** GitHub Actions runs since 2026-12-30 18:55 UTC stay `queued` with 0 steps (no
runner assigned) and get cancelled by the next push. Actions is enabled, the repo is public and
githubstatus is OK. Check repo or account Actions settings/billing (the `gh` token lacks the `user`
scope). The `main` merges above are verified only by local gates.

## Branches in progress (unmerged, worktrees under `.claude/worktrees/agent-<id>/`)
Each has review history; findings are in the transcript. Merge order: insights, then
test-selection (rebase and wire), then call-graph, then C grammar, then GNN.

1. **Insights/patch/CLI root-cause fixes**: `worktree-agent-adb3836ab18447d8e` @ `ebfa9cf`,
   already rebased on `main`. Done so far:
   - the clone bucket cap is removed;
   - SCC minimality is bounded and honest (`minimal: false`);
   - `type: ignore` clusters are gone;
   - the `. get(` trigger is fixed;
   - `axiom check --base` gates **changed lines** via `cli.changed_hunks(root, base)` (symlink-safe,
     `--no-relative`, inert git config);
   - the parser records decorators plus their first line for Python/JS/TS/Rust/Java, and the
     decorator fallback is deleted.

   **Open (round-3 review):**
   - (1) HIGH: lazy fetch in a partial clone runs `core.sshCommand`. Fix: one inert-git helper
     for all git calls, with `GIT_NO_LAZY_FETCH=1`, `protocol.allow=never`, filters blanked,
     hooksPath, fsmonitor and dirty submodules, and a promisor-repo test.
   - (2) O(k^2) nested-member filter: bucket by file.
   - (3) single-linkage chaining makes false clone groups: use leader clustering with J>=0.85
     to the leader, plus drift and star tests; the 6000 near-clone case must be <=1.5x main.
   - (4) fail-unsafe: a cross-file reader of a changed module constant is not gated; resolve it
     via `ParsedFunction.imports`.
   - (5) surface `minimal:false` in the dashboard.
   - (6) use union-find `find()`.
2. **Test selection + per-user roots**: `worktree-agent-a941eefee34b94dd4` @ `3b676d5`. Done:
   - `{user}` in `AXIOM_ALLOWED_ROOTS` means `users.id`;
   - roots are re-validated on every access (403 for the owner, 404 for others);
   - WebSocket close code 4430;
   - fail-safe selection: tree-sitter comments, base-revision parse, explicit prose list,
     deletions/config/conftest mean run_all;
   - `POST /insights/{id}/impact` takes an optional `base`;
   - hardened server-side git (pinned `--git-dir`/`--work-tree`, `GIT_*` dropped, filters, hooks
     and submodules neutralised, 60 s timeouts, size caps, objects/ symlink and alternates
     refused).

   **Open:** after insights merges, rebase, replace the body of `cli._impact_changes` with
   `changed_hunks`, and unify the inert-git helpers (keep the hook and submodule handling).
   Measured: one-function edits run_all 50% in `axiom/` with ranges plus base, vs 91% whole-file.
   The rest is inherent (no static edge from tests). Then a final review.
3. **Call-graph accuracy**: `worktree-agent-a626bfa97c294d98f` @ `0df7534`.
   - Edges carry confidence `exact|import|guess`; guesses are off by default
     (`--include-guessed`).
   - New `REF` edges; constructor edges; the `mod.py`/`index.py` fix; `scripts/eval_callgraph.py`
     (jedi oracle) plus a CI job.
   - Jedi recall: AXIOM 0.82 to 0.90, click 0.51 to 0.72, requests 0.33 to 0.55, with precision
     >=0.99.
   - Golden re-recorded (edges only).

   **Open:** Opus review (it was stopped mid-run, so restart it): whether the kept
   `_COMMON_METHODS`/`_FRAMEWORK_RECV` allowlists are a workaround, and Django 1-CPU timing on an
   idle machine (instructions +1.6%).
4. **Real C grammar (tree-sitter-c)**: `worktree-agent-abd773b6c98294030`.
   - `e67bf92` is the last green commit: 0 keyword units, 0 real functions lost, 11 lost calls,
     but **5.7x slower parse**.
   - `c78587b` is an unfinished WIP of the fix, with gates not run: parse only broken top-level
     chunks as standalone slices, and batch candidates per chunk delta-debugging style
     (bisect only on failure).
   - Target <=1.3x main, timed as interleaved main/branch pairs. The lost/gained list is in the
     session scratchpad (`c_diff.txt`; may be gone).
5. **GNN CVE-fix dataset**: `worktree-agent-a28c0ef77953df978` @ `2dff023`. WIP, unreviewed:
   - `scripts/build_cve_dataset.py`, the `train_gnn.py` changes and `eval/cve/` were saved
     uncommitted at pause.
   - Dataset built: 800 OSV PyPI/npm fix commits, 656 repos with data, 1169 samples, 2.1M
     functions, 5549 positives, in `/tmp/claude-1000/cve_data` (1.2 GB, tmp, may vanish).
   - Retraining (split by repo, vs the rule score and a logistic-regression baseline) did not
     report results.
6. **Dashboard e2e flakes**: `worktree-agent-afc5685d5aa12c043` @ `fda0f0d`, WIP.
   - Flakes are seen under load (`insights.spec.ts:14`, 3 others), root cause unknown.
   - Rule: no retries, timeouts or skips; reproduce under CPU load, fix the cause, 0 failures in
     >=200 runs.

## Still to do after these
- ast_service items: vitest/jest `it()` callbacks as test units; calls inside Rust macros; drop
  `@overload` stubs; respect `.gitignore` and nested repos; remove the regex fallback parser.
- api/graph O(N log N) work off the event loop.
- Deeper taint: worklist fixpoint (helper chains depend on definition order today), cross-file over
  exact edges by default, method helpers, declarative sanitizer/sink models.
- Release v2.1.4 once CI runs green: bump pyproject, `axiom/__init__`, both package.json and
  lockfiles, Helm, PRODUCTION.md/DEMO.md/CLAUDE.md; date the CHANGELOG; tag `v2.1.4`.

## Environment notes
- `~/.local/bin/axiom-up` starts the backend on 127.0.0.1:8100 (k3s holds 8000) and the dashboard
  on :5173. It no longer exports `AXIOM_EBPF_TOKEN`, because the backend reads the rotating token
  file.
- Backend, dashboard and Ollama (`nomic-embed-text`, `qwen2.5-coder:7b`) are running. No tracer is
  running.
- BCC is only in system Python 3.14; `axiom trace` symlinks just `bcc` into a temp PYTHONPATH. It
  needs a real terminal for the sudo password.
- Worktree tests: `PYTHONPATH=$PWD /home/hikigaya/Desktop/AXIOM/.venv/bin/python -m pytest`;
  symlink `node_modules` from the main repo for the npm gates.
- Eval corpus: `/tmp/claude-1000/corpus` (re-clone if gone). Timings this session were taken at
  load 10-40, so re-time when idle.
- **Security:** the root password was shared in chat for this session. Change it with `passwd`.

## First 3 steps next session
1. Fix the GitHub Actions queue problem (settings/billing), so CI verifies `main`.
2. Resume the insights builder on its round-3 list, Opus re-review, merge; then rebase and wire
   test-selection, final review, merge.
3. Restart the call-graph Opus review; finish the C chunk-local recovery; review the GNN
   branch results.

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
