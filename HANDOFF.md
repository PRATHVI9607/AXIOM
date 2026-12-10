# AXIOM Session Handoff

## Overnight report (2026-12-01, 00:30 → 06:00 IST)

### Numbers
| Area | Before tonight | Now |
|---|---|---|
| Security recall on known-vulnerable apps (DSVW, dvna, Vulnerable-Flask-App) | 0.40 | 0.97 |
| Security precision on the same apps | 0.33 | 0.94 |
| Findings at or above 0.7 on clean repos (click, requests, express) | 1 | 0 |
| Django `axiom check`, 1 CPU, tests excluded (default) | — | 2.7 s |
| Django `axiom check --include-tests`, 1 CPU | 22.0 s | 9.1 s (test-fixture passwords no longer flagged) |
| Django, 12 cores, cold / warm cache | — | 5.3 s / 3.6 s |
| Backend coverage | 89% | 92% |

The benchmark is re-runnable: `.venv/bin/python scripts/eval_corpus.py --cache /tmp/claude-1000/corpus` (it pins the repos and lists their known vulnerabilities in `eval/corpus.yaml`). For speed, run `.venv/bin/python scripts/bench.py`.

### Built tonight
- **Taint-gated security sinks:** SSRF, path traversal and file inclusion, SSTI, XSS, XXE, open redirect, header and NoSQL injection. Flask, Django and Express request sources are recognised. A sink counts as critical only when user input reaches it.
- **Noise cuts:** race-condition warnings only in concurrent code. Top-level examples, docs and demo folders are excluded, and vendored or minified files are skipped. Weak default secrets are caught (`keyboard cat`, `app.config['SECRET_KEY']`).
- **Insights:** dead code, unused imports and dead files; call cycles with concrete "cut here" suggestions; hotspots; single points of failure; module coupling; duplicate code; test impact. Available through the API, the CLI (`axiom insights | deadcode | impact`), the dashboard and the extension. `axiom check --base` adds report-only notes.
- **Dashboard:** a left sidebar with a project switcher, a plain-language explanation on every metric, and Overview, Graph, Insights, Security and Settings pages. Mobile layout included.
- **Health trends and multi-replica safety on Postgres:** CI now runs the integration suite on Postgres 16.
- **Speed:** single-core 2× faster. Multi-core `--jobs N` and a content cache at `.axiom/cache`, which the GitHub Action also caches.

### Status at 05:30
- Pushed to `main`: `1cbde16`, `57c7424`, `1d34e00` and the Python 3.11 f-string fix. GitHub CI is green on all 7 jobs: lint, py3.11, py3.12, py3.13, Postgres, wheel, frontend. Every local gate was green beforehand:
  - ruff, black, isort and mypy
  - backend tests at 92% coverage
  - the Postgres 16 integration suite
  - dashboard lint, build, 23 vitest and 25 Playwright tests
  - extension compile and 14 tests
  - the corpus benchmark: recall 0.97, 0 gate noise on clean repos
  - `axiom check` on AXIOM itself: "No risky changes found"
- Two Opus reviews ran tonight; every critical and high finding was fixed before the push. The usefulness review drove several fixes: Django `getattr`-dispatched helpers were wrongly marked "safe to delete", cycles ran through test files, and nested functions were listed as duplicates.
- Re-recorded the golden snapshot (`tests/fixtures/golden/snapshot.json`). The only change is the removal of 5 bogus `res.redirect` → `module.exports.redirect` edges; risk scores are unchanged.

### Decisions for you
- **Cache key:** it includes the file path, because function ids depend on it. Moving a file means it is re-analysed. This is cheap, so I kept it simple.
- **Severities (decided 2026-12-01):** request-tainted XSS is now 0.75, so it fails PRs. This follows CodeQL's 7.8 rating for reflected XSS. Open redirect stays at 0.6 (medium, CodeQL 6.1), so it is reported but doesn't fail PRs. XSS is flagged only when an HTML literal and request data meet in one string-building step: an f-string, `%`, `+`, `.format` or `''.join([...])`. HTML escapers count as safe for XSS only: `escape`, `conditional_escape`, `format_html`, `bleach.clean`, `Markup(...).format`, and in JS `escapeHtml`, `encodeURIComponent` and `parseInt`. `<int:>`, `<float:>` and `<uuid:>` route params and `request.method` are not treated as tainted. Known gap: `${req.body.items.length}` still counts as tainted.
- **Module coupling:** now uses call edges plus imports. Each function's imports resolve to project files, relative to the importing file first and then by unique path suffix. An import with no call counts with weight 1.
- **Express inline handlers:** `app.get('/x', (req, res) => ...)` is now a function of its own named `GET /x`, with a synthetic `@app.get` decorator, so dead code treats it as an entry point. This needs an HTTP verb, a string path and at least 2 params. Known gap: jQuery `$.get(url, function (data, status) ...)` callbacks are named as routes too; this has no effect on risk or dead code.
- **Single-core target (met 2026-12-01):** the default Django scan takes 2.7 s on 1 CPU. With `--include-tests` it takes 9.1 s. Half of that is patch verification, which re-parses and re-compiles the whole file for each candidate. The next lever is verifying only the edited top-level statements. Credential literals in test/fixture files (`is_test_path`) are no longer flagged, as either a signal or a patch.

## v2.1.1 released (2026-12-01, afternoon)

- **GitHub Release:** https://github.com/PRATHVI9607/AXIOM/releases/tag/v2.1.1 has the wheel, sdist and `.vsix`.
- **Docker image:** public at `ghcr.io/prathvi9607/axiom:2.1.1` and `:latest`, tagged without the "v" to match Helm. To rebuild the image for an existing tag, run `gh workflow run release.yml --ref main -f tag=vX.Y.Z`.
- **Release process:** bump the version in `pyproject.toml`, `axiom/__init__.py`, both `package.json` files, Helm and `PRODUCTION.md`. Date the changelog section, push, wait for CI, then `git tag -a vX.Y.Z && git push origin vX.Y.Z`. The workflow does the rest.
- **Marketplace:** publisher `LokiPrathvi`, trusted publishing (OIDC, environment `marketplace`); every `v*` tag publishes. **PyPI** is still off: it needs a pypi.org trusted publisher plus the repo variable `PYPI_PUBLISH=true` (PRODUCTION.md §Releases).
- **Benchmark:** 5 vulnerable apps (DSVW, dvna, Vulnerable-Flask-App, PyGoat, NodeGoat), recall 0.98 and precision 0.85, with 0 gate hits on click, requests and express. Remaining errors are listed in CHANGELOG 2.1.1.
- **Extension icon:** `vscode-extension/media/icon.svg` is the colour source; `icon.png` is rendered from it with `resvg -w 128 -h 128`.

## v2.1.0 (2026-12-01, 10:30 → 12:00 IST)

Tagged `v2.1.0`; CHANGELOG has the full list.
- **Benchmark:** recall and precision are both 1.00 on the vulnerable apps, with 0 noise on click, requests and express.
- **New rule, helper sinks (Python, same file):** `FETCH = lambda u: urlopen(u)` followed by `FETCH(request...)` is SSRF. The rule matches plain-name calls and checks which parameter position carries the request data. A helper that validates its input (`is_safe_url`, `x in ALLOWED`) does not pass the sink on.
- **Module-level lambdas** are now graph functions. They link only from their own file or through an explicit import.
- **False alarms removed:** `jwt.encode` output in a header is no longer header injection, and `$.get` / `axios.get` callbacks are no longer named as routes.
- **Login rate limit** is stored in the DB (`login_attempts`, migration `0006`) and shared by all replicas. Run `axiom migrate` on upgrade.
- **Fixed after the tag:** `helper(**d)` now maps dict-literal keys to parameters (it falls back to all parameters only when the keys are unknown). `k = (lambda ..)` and `B, H = (2, lambda ..)` are named, and `x = 1, lambda ..` no longer names the lambda `x`.

## Day session (2026-12-01, 09:30 → 10:30 IST)

All work is pushed to `main`, and CI is green on all 7 jobs. Commits:
- `0d1df11`: credential literals in test/fixture files are no longer flagged, as either a signal or a patch. Django `check --include-tests` on 1 CPU went from 21.4 s to 9.1 s. Default output is byte-identical.
- `7bc4c25`:
  - Request-tainted XSS now scores 0.75, so it fails the gate. Precision fixes came with it: HTML-only escapers, a same-node HTML build rule, typed route params, and `request.method`.
  - Inline Express handlers are parsed as `GET /path` functions.
  - Module coupling includes import edges.
- `1ab7122`: a precise `unchecked_null` prefilter (`_maybe_null`). Its regexes are possessive, after a review found a ReDoS. Output is identical across 3080 corpus files.

Numbers: eval corpus recall is 0.97, with 0 gate hits on click, requests and express. Django default on 1 CPU was about 2.7 s on an idle machine (3.5 s under load average 2.5). Coverage is 91.35%.

Environment notes:
- The corpus lives in `/tmp/claude-1000/corpus` and is wiped on reboot. Run `scripts/eval_corpus.py --cache /tmp/claude-1000/corpus` to re-clone it, then `git clone --depth 1 https://github.com/django/django` into the same folder.
- Local Postgres tests need `docker run --network host -e PGPORT=55433 ...`. Docker port mapping resets connections on this machine.

Next session, first steps:
1. Recall memory and read this section.
2. Optional: the remaining 1-CPU cost is tree-sitter parsing plus `_Ctx` for files with real triggers. Profile before touching it.
3. Optional known gaps:
   - `${req.body.items.length}` is still treated as tainted for XSS.
   - jQuery `$.get` callbacks are named as routes (harmless).
   - `d . get(k).x` is not triggered.

## Session Date
2026-11-30, 21:40–23:30 IST. v1.0.0 → v2.0.0 hardening and accuracy release.

## What Was Accomplished This Session
The session started from a full external code review (P0–P3: security, a wrong blast-radius
algorithm, data loss, packaging, CI). Haiku readers verified every claim against the code.
Six Sonnet builders, each owning a separate set of files, fixed them in parallel. Two Opus
reviews followed; the first found 24 more issues, and all were fixed. Commits
`bea058b..2012c4a` on `main`:

- **Security:**
  - Binds to loopback by default.
  - `validate_startup` refuses a non-loopback bind unless auth, RS256 keys and
    `AXIOM_ALLOWED_ROOTS` are set.
  - Random dev secret per process.
  - Ownership checks (404) on every route and on the WebSocket.
  - Path confinement, including symlinks.
  - Working API keys (list/revoke/scope).
  - Single-use rotating refresh tokens (`revoked_tokens`).
  - TrustedHost check (DNS rebinding), bind guard on the real listen address, WebSocket Origin
    check.
  - OAuth state bound to a cookie, GitHub sign-up allow-lists.
  - SQLite foreign keys and FK cascades.
  - eBPF tracer loopback-only, with a token and a uid filter.
  - No raw source sent to non-loopback embedders or Chroma.
- **Accuracy:**
  - Blast radius follows callers, with reachable nodes only and real paths
    (damped max-product, decay 0.85).
  - Per-file graph merge with deletes and renames, so the graph is no longer wiped on save.
  - Grammars for TSX, Rust and Java, real C++ names, qualified names, stable IDs.
  - Receiver-aware call resolution with a builtin-method stoplist.
  - Transparent risk: CWE-style severity bands, comments and strings masked, `risk_breakdown`.
    The fake random-weight "GNN" was removed.
  - Entropy and prefix-based secret detection (`axiom/services/credentials.py`).
- **Patches:** minimal AST edits. A patch is `verified` only if it compiles, the finding is
  gone and nothing outside the edit changed. SQL fixes are verified only when the driver is
  traced. Shell fixes are verified only for f-strings without metacharacters.
- **Latency:**
  - Graph build is O(V+E); 10k functions take about 0.5 s.
  - Blast radius takes 0.02 ms on average and is cached with a thread-safe LRU.
  - All CPU work runs in an executor, including snapshot encode/decode.
  - Incremental analysis skips unchanged files by content hash.
  - `axiom check` on this repo went from 2.8 s to 1.4 s.
- **New features:**
  - `axiom check` offline PR gate: `--base`, the formats text/json/sarif/github,
    `--include-tests`, `--exclude`, `.axiomignore`, and module-level findings.
  - Rewritten GitHub Action.
  - Persisted graph snapshots.
  - Live WebSocket UI in both the dashboard and the extension.
  - Dashboard: Barnes-Hut graph, function panel, patch diffs.
  - Extension: real Show Blast Radius and Analyze Workspace commands, delete/rename watchers.
- **Platform:**
  - Dependencies upgraded (FastAPI, SQLAlchemy 2.1, React 19, Vite 8, Tailwind 4, TS 7).
  - The wheel now ships migrations and the eBPF source.
  - CI matrix py3.11–3.13 with an 80% coverage gate.
  - Non-root Docker image.
  - Helm: single replica, migrate Job, Secret, auto-generated eBPF token.
- **Repo hygiene:**
  - `build/` untracked.
  - Migrations moved to `axiom/migrations/`, eBPF source to `axiom/ebpf/`.
  - `CLAUDE.md` trimmed from 14 KB to 3 KB.
  - New `.claude/BRIEF.md` and agents `axiom-reader` (haiku), `axiom-builder` (sonnet) and
    `axiom-reviewer` (opus).
  - `CHANGELOG.md` added.

## Current State of the Build
- **Phase:** v2.0.0 is feature-complete for Phases 1A–1G. Remaining work is optional
  optimisation (see below).
- **Last completed step:** fixes for the final Opus review: public-bind detection for sign-up,
  k8s probes skip the host check, `.axiomignore` read from base, symlinks confined, JS template
  masking, stricter shell/SQL verification, credential heuristics. All gates green; pushed to `main`.
- **Next step:** check the GitHub Actions run on `main` and the dogfood Action on the next PR.
- **Estimated steps remaining:** 0 required; see the optional list.

## Files Created/Modified
The full list is in `git show --stat bea058b..HEAD`. Key ones:
- `axiom/core/{config,security,database}.py`: settings (host, allowed roots/hosts, GitHub
  allow-lists, `ebpf_token`), `validate_startup`, middlewares, API keys, SQLite pragmas.
- `axiom/api/deps.py` (new): `get_owned_project` and `resolve_in_project(must_exist=)`.
- `axiom/api/*.py`: owner-scoped routes, jobs endpoint, function detail, paginated graph, body
  parameters.
- `axiom/services/ast_service.py`: 7 languages, qualified names, stable IDs, call refs and
  imports, `collect_source_files`.
- `axiom/services/gnn_service.py`: IntentGraph (to/from dict, cached adjacency), call
  resolution, signal-based risk.
- `axiom/services/predict_service.py`: caller-direction blast radius and LRU cache.
- `axiom/services/patch_service.py`: AST patches, verification gate, `PATTERN_SEVERITY`,
  `apply_all`.
- `axiom/services/credentials.py` (new): `looks_like_secret` and `SECRET_MATCHER`.
- `axiom/services/{embed_service,vector_store,ebpf_service,graph_store}.py`: privacy routing,
  per-provider collections with a numpy fallback, real probe, zlib snapshots.
- `axiom/workers/analysis_worker.py`: per-project state, merge, locks, LRU, executor I/O,
  WebSocket events.
- `axiom/workers/ebpf_worker.py` and `axiom/ebpf/syscall_tracer.bpf.c`: loopback, token,
  uid/comm filters.
- `axiom/cli.py`: `serve` / `migrate` / `check` / `analyze`.
- `axiom/migrations/versions/0002..0004`: graph_snapshots and patch columns, FK cascades,
  revoked_tokens.
- `dashboard/src/**`: API client, `useProjectSocket`, ForceGraph, FunctionPanel, DiffView,
  Playwright e2e (mocked and real-backend).
- `vscode-extension/src/**`: client timeouts, backend lifecycle, live WebSocket, watchers,
  `util.ts` tests.
- `axiom-action/action.yml`, `.github/workflows/{test,axiom}.yml`, `Dockerfile`,
  `docker-compose.yml`, `k8s/helm/axiom/**`.
- Docs: `README.md`, `ARCHITECTURE.md`, `PRODUCTION.md`, `PUBLISHING.md`, `SETUP.md`,
  `CHANGELOG.md`, `CLAUDE.md`.
- Deleted: `axiom/models/gnn_v1.npz`, `scripts/gen_gnn_weights.py`,
  `axiom-action/entrypoint.py`, `dashboard/{postcss,tailwind}.config.js`, `build/`.

## How to Run What's Been Built So Far
```bash
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/axiom serve                      # API on 127.0.0.1:8000, SQLite, auth off (loopback only)
cd dashboard && npm ci && npm run dev      # http://localhost:5173 (proxies /api, /ws)
.venv/bin/axiom check . --base origin/main # offline PR gate (exit 1 = risky change)
cd vscode-extension && npm ci && npm run compile && npx @vscode/vsce package
make keys && docker compose up --build     # full stack (Postgres + Chroma)
```

## Tests Passing
- **Backend:** 300+ tests (unit, integration, e2e with a real uvicorn, wheel contents). 89%
  coverage. ruff, black, isort and mypy are clean.
- **Dashboard:** `npm run lint`, `npm run build`, vitest (10), Playwright (6 mocked).
  `npm run test:e2e:real` passed against a live backend with
  `AXIOM_E2E_BASE_URL=http://127.0.0.1:8765`.
- **Extension:** `npm run compile`, vitest (9), and the package builds with vsce.
- **Dogfood:** `axiom check . --base a092a2d` exits 0 with no false positives. The vulnerable
  sample at `/tmp/claude-1000/tp` gives 6 findings at or above 0.7 and 6 verified patches.
- **Not run:** BPF compile/run (needs root and BCC), migrations on a live Postgres, Helm on a
  cluster, the real GitHub OAuth org check, and the Action on GitHub.

## Blockers & Known Issues
- **Risk signals:** regex-based, with no taint analysis. Variables carrying user input aren't
  tracked, and a constant `os.system("ls")` still scores as critical.
- **Call resolution:** name- and receiver-heuristic. Base classes aren't recorded, so
  inherited `self.x()` calls don't link.
- **eBPF:** the runtime-to-function mapping is coarse (exact comm-to-file-stem match).
- **In-process state:** state and locks are per process, so the Helm chart stays at one
  replica. The login rate limit is also per process.
- **Health trends:** `trend_7d` and `trend_30d` stay at 0 because no score history is stored.
- **Helm:** `AXIOM_ALLOWED_ROOTS` must be set and the repos mounted by the operator; the chart
  refuses to start without it.
- **Non-Python patches:** detection only, no rewrites.

## Decisions Made This Session
- **Auth:** loopback-safe default. Auth can only be off on 127.0.0.1.
- **Single-file analysis:** merges per file and never replaces the whole graph.
- **Patches:** minimal diffs with a compile gate, honest about `verified=False` when unsure.
- **Model:** dropped the fake GNN (random weights) for transparent scoring. Honest beats
  impressive.
- **PR gate:** fails on high and critical findings (threshold 0.7). Tests are excluded by
  default.
- **Deployment:** the free default is local `axiom serve` plus the GitHub Action. Helm is only
  for shared servers. Oracle Always Free is the only $0 always-on VM option (2 OCPU/12 GB as of
  Nov 2026).
- **GitHub sign-ups:** blocked until the operator sets an allow-list.
- **eBPF token:** auto-generated by Helm and by `make keys`.
- **Version:** 2.0.0, because of breaking changes. See `CHANGELOG.md`.
- **Commits:** no Co-Authored-By trailer. Push to `main`.

## Environment Notes
- **Machine:** CachyOS Linux 7.3, Python 3.12 venv at `.venv` (system Python is 3.14), Node 22,
  Playwright Chromium installed.
- **Headroom proxy:** active at `ANTHROPIC_BASE_URL=http://127.0.0.1:8787`.
- **CodeGraph:** indexed at `.codegraph/` (gitignored). Run `codegraph sync` after big changes.
  v1.6.7 is available (`codegraph upgrade`).
- **Project agents:** live in `.claude/agents/` and need a window reload to appear as agent types.

## What to Do at the Start of Next Session
1. Read `.claude/BRIEF.md` (layout, contracts, token rules) and this file. Recall memory.
2. Check CI with `gh run list --limit 5`, and fix anything red on the GitHub runners. Likely
   suspects: the Chroma image tag in compose, and Playwright deps.
3. Pick from the optional optimisation list below with the user. Use `axiom-builder` for code
   and `axiom-reviewer` before every push.

### Optional optimisation backlog (ranked)
1. Light intra-function taint: flag a sink only when its argument comes from a parameter or
   request input. This cuts the constant-command false positives.
2. Record base classes in `ast_service` so inherited `self.x()` calls resolve.
3. Store health history per snapshot so the dashboard shows real `trend_7d` / `trend_30d`.
4. Patch analysis takes about 45 ms per file. Pre-filter with cheap substring checks before
   building the AST context.
5. Externalise locks and caches (Redis or Postgres advisory locks) so Helm can run more than
   one replica.
6. JS/TS AST patches (e.g. `child_process.exec` → `execFile`).
