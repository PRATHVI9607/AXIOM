# AXIOM handoff

**Date:** 2027-01-02. **Version:** 3.6.0. Older session logs are in git history; what each release
changed is in `CHANGELOG.md`.

## What was done
3.6.0: "Break it" in the dashboard and VS Code.
- `axiom/api/analysis.py` (`POST /analyze/break`): checks, then a job that runs the `axiom break` CLI
  as a child process. The command comes from `AXIOM_TEST_COMMAND` only, never from a request.
- `axiom/services/break_run.py` (`in_child`): clean environment, 30 minute limit; cancelling sends
  SIGTERM, which ends the tests and removes the copies.
- `dashboard/src/hooks/useBreak.ts`, `components/BreakIt.tsx`, `ForceGraph.tsx` (red marks);
  `vscode-extension/src/extension.ts` (`breakFunction`).
- Dashboard redesign: colours are tokens in `dashboard/src/index.css` (`fg`, `fg-2`, `muted`, `ink-*`,
  `risk-*` for text, `fill-*` for shapes), light values under `[data-theme="light"]`, chosen in
  `src/lib/theme.ts`. Never use raw Tailwind colours: `e2e/theme.spec.ts` checks contrast in both themes.

3.5.0:
- `axiom break` (`axiom/services/break_run.py`, `axiom/recorder/axiom_break.py`): healthy and broken
  runs on temporary copies. Long tracebacks are off, they took most of the time. A first broken run that
  does not end is an error, never "nothing breaks".
- `axiom/recorder/axiom_calls.py`: follows a stack from another thread into the waiting main thread.
- `scripts/eval_blast.py`, `eval/blast/`: every caller gets its turn (`break_target`); one result file.
  The oracle plugin stays separate from the product's plugin on purpose.

3.4.0: `axiom record -- pytest`.
- `axiom/recorder/axiom_calls.py`: pytest plugin that runs in the project's own Python (standard
  library and pytest only). It keeps no frames and knows code objects by id: keeping a frame broke a
  flask test, hashing code made it several times slower.
- `axiom/services/recorded_calls.py`: merges the processes, writes and matches `.axiom/calls.json`.
- `axiom/services/predict_service.py` (`_evidence`): adds recorded callers, drops disproved ones.
- `scripts/eval_blast.py --recorded`, `eval/blast/recorded.json`: records half of the test files and
  breaks functions under the other half. `beets` needs `--pytest-arg=-n0`.

3.3.0:
- `vscode-extension/e2e/`: the packaged extension runs in a real VS Code window against a real
  backend. It found four bugs, fixed in `axiomClient.ts` (token refresh, pasted token), `live.ts`
  (reconnect), `RiskViewProvider.ts` and `RiskDecorations.ts` (stale results).
- `axiom/services/type_flow.py`: special methods that Python runs implicitly, and descriptors.
- `axiom/services/value_flow.py`: a project's own protocols, and callables matched by argument names.
  Also a fix for a cached graph that differed from a fresh one after an edit (in 3.2.1 too).
- `eval/blast/`: `rich` moved to development; `jsonschema` and `paramiko` are held out instead.

Earlier releases are in `CHANGELOG.md`. `scripts/eval_blast.py --truth FILE` keeps the recorded runs,
so a rescore takes seconds.

## Current state
- **Public surfaces:** CLI (`axiom check | insights | deadcode | impact | serve | migrate | user |
  trace`), FastAPI server, React dashboard, VS Code extension `LokiPrathvi.axiom-intelligence`,
  GitHub Action (`axiom-action/`), `ghcr.io/prathvi9607/axiom`, Helm chart, PyPI `loki-axiom`.
- **Accuracy:** the README table is generated from `eval/` and checked by `scripts/eval_all.py --check`.
  Of 42 metrics, 12 pass, 20 are not reached, 4 are not proven, 2 are unreviewed and 4 unmeasured.
- **Weakest held-out results:** blast radius recall 0.34 and precision 0.70, or 0.73 and 0.71
  with a recording (goal 0.85); JS/TS call
  recall 0.55 (goal 0.90), with immer alone at 0.16; CVE function detection 0.20 (goal 0.85).
- **Dead code:** 91% of 405 orphaned functions listed (interval 84% to 97%, so the 90% goal is not
  proven); 10 of 8,631 live functions listed, none as high.
- **Unmerged branches:** `worktree-agent-a69e88ef1c1a16613` (history replay, test labelling and JUnit
  upload for calibration; unfinished, the owner wants it kept for later), `editor-save-history`,
  `fix-impact-uncommitted` and `worktree-agent-a50cacff80c8f4278`.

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
cd vscode-extension && npm run compile && npm run lint && npm test && npm run test:e2e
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

- Rejected for the blast radius, because precision fell more than recall rose: following generators
  to where they are consumed (+0.02, −0.05) and following guessed edges (+0.015, −0.018).

- Rejected too: not following calls inside a broad `try`/`except`. On eight development projects it
  moved precision from 0.588 to 0.589 and recall from 0.875 to 0.871.
- Rejected: a learned probability for each caller. On seven development projects a logistic and a
  boosted model, tested on a project they had not seen, were no better than the rule.
- `axiom break` and prediction are both needed: scored on other tests (four development projects, targets
  that the recorded half runs) what broke was right 90% of the time and found 72%; the prediction
  was right 77% and found 93%.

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
1. Blast radius: a recording finds 73% on held-out projects, jsonschema only 48%. Offer `axiom break`
   in the dashboard and the editor; today it is a command only.
2. JavaScript and TypeScript recall (0.55) is the next weakest: immer-style proxies and plugin tables.
3. Ask the owner when to finish the calibration branch.
