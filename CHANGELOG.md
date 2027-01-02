# Changelog

## 3.6.0 — 2027-01-02

### Added
- **A "Break it" button in the dashboard and "AXIOM: Break This Function" in VS Code.** They do what
  `axiom break` does and show what really fails; the dashboard marks it in red on the graph. They run
  your tests, so they are off until the server is started with `AXIOM_TEST_COMMAND` (in VS Code:
  `axiom.testCommand`). A request cannot choose the command, a server with sign-in refuses, and one
  run at a time is allowed. Tests do not see the server's own settings, such as its database.
- **Light mode in the dashboard.** It follows your system until you choose, with the button in the
  header or under Settings. Every text on every page is tested for contrast in both themes.
- `axiom break path/to/file.py:42` breaks the function at that line.

### Changed
- The dashboard is easier to read: larger text, plain words instead of internal names
  (`shell_injection`, PageRank, `fan_in`), one short explanation per page with what to do, and the
  function panel in clear sections. Health is shown out of 100. Files without findings take one line.
- The graph fills its space, labels no longer touch the dots, and High and Critical have own colours.

### Fixed
- The hotspots page scrolled sideways on phones.
- With "reduce motion" on, colour changes still rippled through the dashboard.
- `axiom break` could not name one of two functions with the same name, such as a property and its
  setter. Give the line.
- Stopping `axiom break` with SIGTERM left the tests running and the copies on disk.
- The dashboard and the extension showed every conflict (409) as "No graph yet", for example when a new
  project overlaps one of another user. They now show the server's reason.

## 3.5.0 — 2027-01-02

### Added
- **`axiom break path::function -- pytest`: break one function and see what really fails with it.** The
  tests run on a healthy copy of the project and again with the function failing, and the two are
  compared. It lists what broke, what called the function and coped, and what is only predicted. The
  broken run is repeated until every caller has had its turn. Your files are never changed: each run
  has its own temporary copy, and the failure is raised in memory. Python 3.12+, pytest.

### Fixed
- **`axiom record` dropped real callers when tests run the code in another thread**, as web test clients
  do. The recorded stack ended at the thread, and a caller that was waiting behind it counted as
  disproved. The recorder now goes on in the main thread, and a stack that leads to no test no longer
  disproves anything. Record again: a recording of 3.4.0 is not used.

### Measured
- **The blast-radius measurement was unfair, and is corrected.** An injected failure ends its test, so
  callers that would have come later never ran and were counted as wrong. Now each of them gets its
  turn. This also finds more callers that break (1559, before 1162), so recall is not easier to reach.
- Four held-out projects, with a recording: recall 0.727 (95% interval 0.659–0.782), precision 0.705
  (0.640–0.769). 3.4.0 measured the same way: 0.703 and 0.722.
- From the source alone: recall 0.339 (0.262–0.419), precision 0.699 (0.639–0.758). Not changed by this
  release. **The goal of 0.85 is not reached** by either.
- Numbers of earlier releases are not comparable with these.

## 3.4.0 — 2027-01-02

### Added
- **`axiom record -- pytest`: the blast radius uses the calls your tests really made** (Python 3.12+,
  pytest, also with pytest-xdist). It adds callers that the source does not show, and drops a listed
  caller that shared at least three tests with the function without ever being above it on the stack.
  Code edited since the recording is never dropped. `axiom check`, the dashboard and the VS Code
  extension use the recording, `.axiom/calls.json`, when it exists; without it nothing changes.

### Measured
- On four held-out projects (networkx, beets, jsonschema, paramiko; 1162 callers that broke), with
  one half of the test files recorded and the failures caused only under the other half:
  - recall 0.689 (95% interval 0.625–0.746), against 0.374 (0.303–0.445) without the recording;
  - observed precision 0.481 (0.408–0.572), against 0.503 (0.415–0.605): no proven change.
- **The goal of 0.85 is not reached.** Without a recording the blast radius is as it was in 3.3.0.

## 3.3.0 — 2027-01-02

The VS Code extension is now tested in a real window, which found four bugs. The blast radius follows
more kinds of Python calls. That helped the projects it was developed on, but hardly the held-out
ones.

### Added
- The Python call graph follows calls that the source does not spell out:
  - special methods run by truth tests, operators, hashing, formatting, `copy` and `yield from`;
  - descriptors (`__get__`, `__set__`), also when they are fields of a class;
  - a project's own protocols, such as `__rich_console__`, called on a value of unknown type;
  - a callable of unknown origin, when its parameter names match only a few functions.

### Security

- **VS Code: a pasted token replaces the whole login.** The refresh token of the earlier login was
  kept, so after a wrong or expired token the extension silently went on as the earlier user.

### Fixed

- After an edit, the cached call graph could differ from a fresh one: a parameter that a nested
  function uses was not joined to its group. 3.2.1 has this bug too. Random edits on real projects
  found it.
- VS Code: requests refused at the same moment (at every start with an expired token) each used the
  one-time refresh token, and the losers deleted the new one: the login ended at the next expiry.
  They now share one refresh, also between windows.
- VS Code: live updates stopped for good when the access token expired. The connection now renews
  the token, and after any gap it fetches what it missed.
- VS Code: the side bar kept the old score and functions after a save.
- VS Code: a fixed risk stayed in the Problems list when its file was no longer in front.

### Tests

- The packaged extension is tested in a real VS Code window against a real backend, on the newest
  and the oldest supported version (`npm run test:e2e` in `vscode-extension`).

### Measured
- Blast radius on four held-out projects (networkx, beets, jsonschema, paramiko; 1193 callers that
  broke): recall 0.404 (95% interval 0.339–0.469), observed precision 0.572 (0.484–0.696). 3.2.1 on
  the same runs: 0.398 and 0.597. **The goal of 0.85 is not reached**, and the change is within the
  error.
- A plain name search finds more of these callers (recall 0.496), with precision 0.069.
- On the eleven development projects recall rose from 0.62 to 0.70, and precision fell from 0.51 to
  0.49.
- These numbers cannot be compared with the 0.51 and 0.62 published for 3.2.1. `rich` moved to the
  development projects, and two harder projects took its place (`eval/blast/PROTOCOL.md`).

## 3.2.1 — 2027-01-01

Fixes from a second outside review, and more callers in the blast radius.

### Security
- **The login limit holds under parallel guesses on PostgreSQL.** Two attempts could each be counted
  before the other was written, so more than the allowed number got through. Attempts on the same
  address or email now wait for each other.
- **`create_app(settings)` applies all of its settings.** Only CORS and Host checks followed them:
  an app created with `AXIOM_AUTH_REQUIRED=true` served without auth when the environment had it
  off. Auth, token keys, allowed roots, WebSocket checks, the bind guard, startup checks, the database
  and the analysis services now follow the app. A second app with other settings cannot run in the
  same process. `axiom serve` was not affected.
- A `.env` in the working directory can no longer raise the log level above `WARNING`, which hid the
  warning that the file was ignored, nor stop the server with an invalid port or level.

### Fixed
- A user invited with `axiom user add` can sign in with GitHub when a sign-up allowlist is set, as the
  documentation says. The verified primary address is still required.
- A tracer counter too large for a float no longer makes the runtime, overview and function pages
  answer 500.

### Changed
- **The blast radius follows more Python calls**: methods looked up by a built name
  (`getattr(self, f"visit_{kind}")`), functions held in a table of a module or class, property
  setters and deleters, and receivers that only some bindings give a type. On the three held-out
  projects it finds 51% of the callers that break (47% before), and 62% of what it lists broke (63%
  before). The goal of 85% is not reached. The graph step takes about 5% longer on Django.

## 3.2.0 — 2027-01-01

Better graphs: Python values and types, JavaScript and TypeScript, blast radius, dead code, and faster
editor saves.

### Added
- Python calls through function values are now in the call graph: callbacks, factories, registries
  and stored attributes, as `flow` (one candidate) and `may` (several) edges. They are less certain
  than name and type links, so risk scores, sink paths and hotspot or cycle metrics do not read
  them. Blast radius, test selection, dead-code liveness and the graph view do.
- More Python receivers are typed: objects that are called (`self.convert(x)` of a class with
  `__call__`), annotated fields of a class body, and what a `list[T]`, `dict[K, T]` or
  `Iterator[T]` holds.
- Methods that run without being named are linked: a property read, and `for`, `in`, `[]`,
  operators, `len()`, `str()` and the like on an object that defines them.
- As `may` edges: overrides in subclasses of any typed receiver, and the methods a library can call
  back on an object of yours (`TextWrapper.fill` running your `_wrap_chunks`).

- **JavaScript and TypeScript calls are followed through values**: `require` and `import` across
  modules and workspace packages, `module.exports`, prototypes, classes, mixins, callbacks and
  computed keys. On two held-out projects the graph finds 55% of the calls their tests make (9%
  before), and 95% of the calls it lists were seen to happen (87% before). The goal of 90% recall is
  not reached. Hosted or local, it reads only files inside the scanned project.

### Changed
- **Dead code reads Python names by Python's scoping rules.** A local variable, `json.load` or
  `self.close` of an unrelated class no longer keeps your function of the same name alive; unused
  properties are reported; and a base class imported from your own project or the standard library
  no longer makes its methods doubtful.
  Measured on 405 real functions orphaned in 11 unseen repositories (`eval/orphans`): 75% are in the
  high band (52% before) and 91% are listed (84% before; vulture 82%). Of 8,631 functions their tests
  run, it lists 10, none as high; vulture lists 638. Whether that meets the 90% goal is not proven:
  the interval is 84% to 97%.
- A JavaScript edit follows the values of the whole JavaScript program again: 0.4 s in a project of
  600 functions, 3.4 s in one of 7,000.
- Saving a file in the editor now answers with updated risk and blast radius from an incremental
  rebuild (`POST /api/v1/analyze/save`); the snapshot is written once saves pause. On Django
  (33,000 functions) half of the saves answer within 1.1 s and 95% within 3.1 s; the slow ones
  meet the snapshot being written.
- **Blast radius of Python code follows calls, not mere mentions.** It now includes callers reached
  through callbacks, overrides and properties, and no longer lists a function that only names the
  target without calling it.
  Measured on three held-out projects by making functions fail under their own tests
  (`eval/blast`): it finds 47% of the callers that break (37% before), and 63% of what it lists
  broke. The goal of 85% is not reached.
- The first scan of a Python project is slower: on Django the graph step takes 21 s of CPU, where
  function-value links alone had it at 17 s.
- The server collects garbage in larger steps, which also shortens a workspace scan.
- The call-graph benchmark counts a property read as a call, and no longer asks jedi about methods
  that no name spells; a runtime trace judges those.

### Fixed
- Dead code no longer lists methods found by a built name (`getattr(self, f"visit_{kind}")`),
  `_repr_html_`-style hooks, `(function name() {})()` and C macros, and a `#` inside a string no longer
  hides the call after it.
- **The API answered before it had saved.** The session committed after the response was sent, so a
  client could get a 404 for the project it had just created, and a failed commit was still answered
  as "created".

## 3.1.0 — 2027-01-01

Security release. Items marked **BREAKING** may need action before the server starts.

### Security
- **BREAKING. A `.env` in the working directory may set only `AXIOM_PORT` and `AXIOM_LOG_LEVEL`.**
  Starting the server inside a cloned repository let that repository's `.env` choose the token secret
  (and so forge an admin login), the database, the GitHub OAuth client, the URL that receives the
  login token and the embedding server. The old list of blocked keys was incomplete; now every other
  key is ignored and named in a warning. Export your own file: `set -a; . ./.env; set +a`.
  `docker compose` is not affected.
- **BREAKING. GitHub sign-up is closed by default**, also behind a proxy on loopback, where it was open
  to anyone. Use `AXIOM_GITHUB_ALLOWED_USERS` / `_ORGS`, invite with `axiom user add`, or set
  `AXIOM_OPEN_SIGNUP=true`.
- **Account takeover:** GitHub sign-in linked an existing account by the profile email, which proves
  nothing. It now links only by the primary address GitHub reports as verified.
- **BREAKING. With auth on, `AXIOM_ALLOWED_ROOTS` is required on loopback too**, and a public name in
  `AXIOM_BASE_URL` or `AXIOM_ALLOWED_HOSTS` requires auth, RS256 keys and allowed roots.
- **BREAKING. Several workers without RS256 keys or a shared `AXIOM_JWT_DEV_SECRET` are refused** (each
  signed with its own random key), and that secret needs 32 characters or more.
- Login limits: added limits per email (30/min) and per address (60/min), so neither many addresses
  nor password spraying get around the old one. Only failures count, parallel guesses cannot slip
  past, and an IPv6 /64 counts as one address.
- Test selection (`impact`) read a few project files without confining them to the project root, so a
  symlink swapped in during a request could be followed.

### Fixed
- Emails are stored and compared trimmed and in lower case; `Bob@x.io` could not log in as `bob@x.io`.
  The migration stops, naming the user ids, if two accounts differ only in case: change or delete one.
- The migrated schema allowed NULL in 20 columns that the models declare NOT NULL. Jobs, functions,
  patches and API keys without a project or user, which the API could not reach, are deleted.
- Finding removed files took quadratic time in the number of changed files.
- `GET /graph/{id}/runtime` answered 500 on a malformed tracer counter.
- A history limit of 1 point crashed.
- The server paused Python's garbage collection for the whole process while it computed insights.

## 3.0.2 — 2027-01-01

### Fixed
- With auth on, password login (`/auth/local`, the dashboard sign-in page) was unusable: nothing
  created a user with a password. Added `axiom user add`, `axiom user add --reset-password` and
  `axiom user list`; the password comes from a prompt or `--password-stdin`, never argv or env.
  See PRODUCTION.md for the first admin.

## 3.0.1 — 2027-01-01

### Fixed
- `axiom impact --base` and `axiom check --base` ignored edits that were not committed yet. On a
  work tree with local changes, impact printed "no tests reach the changed code" and check scanned
  0 changed functions, even though both scan the work tree. Uncommitted edits inside the project
  now count: edited tracked files by their changed lines, new, filtered or unreadable files as a
  whole, and a deleted source file makes impact run every test. Uncommitted edits outside the
  project (a sibling project in a shared checkout) still never count.

## 3.0.0 — 2027-01-01

Items marked **BREAKING** need action or change behaviour you may depend on.

### Security
- **BREAKING. Property-check sandbox escape (affects 2.1.3).** With property checks enabled
  (`AXIOM_PROPERTY_CHECKS=1`), code from an analysed repository could escape the check's sandbox
  and run, reaching `posix.execv`. 2.1.3 used no Landlock, so every system was affected. The known escapes are closed:
  `asyncio.gather` / `get_loop` are removed, `_` attributes are rejected, format-string fields are
  blocked, and the check runs only under Linux Landlock ABI 6 (elsewhere it is skipped).
  **Upgrade.** If you cannot, turn property checks off.
- **BREAKING. `property_check` values changed:** `passed`, `failed: <why>` or `skipped: <why>`
  instead of the bare `failed` / `skipped`. A patch must still pass each input to the sink it
  reached before, and a SQL fix must keep the same statement.
- **Security:** API reads of tenant project files (analysis, patch generate, insights) are confined to the project
  root, so a symlink swapped in after the path check is refused. Patch generate returns 413 for files over 1.5 MB.
  Hardlinks are not covered: keep `fs.protected_hardlinks=1` on multi-user hosts.
- **Security:** `POST /insights/{id}/impact` with `base` runs in a Linux Landlock sandbox; a
  multi-user server without Landlock answers 501 (the extension then asks without `base`).
- **Security:** with auth on, `POST /projects` returns 409 when `root_path` equals, is inside or
  contains a root registered by another user. `AXIOM_ALLOWED_ROOTS` accepts `{user}`
  (for example `/srv/repos/{user}`, `{user}` = user id) to confine each user to their own subtree.
  Project roots are re-checked against the allowed roots on every access (403; delete still works).
- **BREAKING. Tracer security (breaking):** the token is no longer sent over the socket; API and tracer prove
  it to each other with an HMAC challenge-response, so restart both after upgrading.
  `AXIOM_EBPF_TOKEN`, `AXIOM_EBPF_TRACER_HOST` and `AXIOM_EBPF_TRACER_PORT` are now read only from
  the process environment, never from `.env`. Each connection has a 2 s deadline (at most 64 at
  once; a new one evicts the oldest unauthenticated one), so a slow client cannot hold up the API or `--stop`.

### Added
- **Fact store** (`axiom.facts`): an indexed store of facts built from the graph by built-in
  providers, checked equivalent to it. Groundwork only: no command or endpoint reads it yet.
- **Real-backend e2e:** the dashboard and CLI are tested against a running backend in every gate.
- **Dashboard:** password sign-in and a test impact view.
- **LLM patches** are verified on benign inputs with sinks stubbed; methods and coroutines are
  property-checked, and a skipped check says why. Few patches verify (README, "Measured accuracy").
- **Detection:** more sink and source models, taken from real CVE misses (recall is still low:
  README, "Measured accuracy").
- **Code search:** `GET /api/v1/search/{project_id}?q=&k=`, `axiom search "<words>" [--path .] [-k 10]` (no server
  needed), a search box in the dashboard header (every page) and `AXIOM: Search Code` in VS Code. Without an embedding model the
  ranking is BM25 over names, paths and source and the answer says so (`semantic: false`). With a remote embedding provider your query
  With a model, BM25 also reorders the hits below the best one (`eval/embed/README.md`); no reranker is shipped.
  text is sent to it; project source still is not.
- **Test selection from coverage:** `axiom impact` and the impact endpoint add tests from
  `pytest --cov-context=test` data recorded with `axiom impact --record-coverage -- <pytest>`
  (needs the `coverage` extra).
- **Edge confidence:** every call edge is `exact`, `import` or `guess` (unique method name on an
  unknown receiver, several candidates, or a base class or method chosen only by proximity). Blast
  radius, cycles and hotspots ignore guesses unless `--include-guessed` / `include_guessed`;
  dead code and test impact always count them. The dashboard draws them dashed.
- **`REF` edges:** a function passed around by name (`run_in_executor(None, fn)`, `key=fn`,
  `arr.map(fn)`, `onClick={fn}`) is followed by blast radius, dead code and test impact.
  `GET /graph/{id}` now returns `CALLS,REF` by default.
- **`axiom trace`:** starts the eBPF tracer through `sudo` as a separate loopback process, with a
  0600 token file (`$XDG_DATA_HOME/axiom/ebpf.tok`) that `axiom serve` picks up on its own when
  `AXIOM_EBPF_TOKEN` is unset. Finds the distro's BCC bindings; `axiom trace --stop` stops it.
  Every start issues a new token. The worker gains `--token-file`.
- **Runtime data in the dashboard:** `GET /api/v1/graph/{id}/runtime` (opened paths for admins
  only), a Runtime section in the function panel and a tracer status card in Settings.
- **VS Code:** Python quick fixes preview an AXIOM patch as a diff and apply it only if verified and the file is unchanged; new command `AXIOM: Fix this function`.
- **API:** `limit`/`offset`/`q`/`sort`/`order` on the insight lists (`X-Total-Count` header, `total` for dead code),
  new `GET /graph/{id}/functions`, `/files` and `/subgraph`, `refs_limit` on function detail. Defaults are unchanged.
- **Parsing:** `.c` files use the C grammar, with local recovery around macros it cannot parse;
  overload stubs are skipped; Rust macro calls and JS test callbacks are read.
- **Measurement:** benchmarks for call graph, test selection, dead code, clones, code search, LLM
  patches and CVE detection, summarised with 95% intervals in `eval/SUMMARY.md` and the README.

### Changed
- **BREAKING for WebSocket clients. The `ready` frame now carries `version`** (the analysis
  version), and graph, insight and search replies say which version they show. Clients that compare
  the whole frame must allow the new field.
- **BREAKING. Call graph:** Python receiver types are inferred, so far more calls are linked. Links are cached
  per function and re-resolved only when something they looked up changes. Accepted cost on Django
  (one CPU, user-space instructions): a cold run +27% without the cache and +38% when it fills it;
  warm runs and runs after an edit stay within +3%.
- **BREAKING. Embedding model:** the default is now `qwen3-embedding:0.6b` (was `nomic-embed-text`). Run
  `ollama pull qwen3-embedding:0.6b` (640 MB), or set `AXIOM_OLLAMA_MODEL=nomic-embed-text` to keep the old one.
  Docstring-to-function MRR@10 rose from 0.48 to 0.68 at about 1.5x the embedding time (`eval/embed/README.md`).
- **BREAKING. API change:** `GET /graph/{id}/function/{fn}/similar` now returns `{semantic, results}` instead of a bare list.
  The dashboard panel is called "Related functions", shows rank order instead of a percentage, and says
  "matches words only" when there is no embedding model.
- **BREAKING. Upgrade note (embeddings):** vector collections are now named by provider, model and document prefix, so vectors of
  two models are never compared, and nomic-embed-text, qwen3-embedding and embeddinggemma now get their documented
  query/document prefixes. Vectors stored by earlier versions are not read: **re-run the workspace analysis once per
  project** after upgrading or after changing `AXIOM_OLLAMA_MODEL`. It embeds every function the current space lacks,
  including unchanged files (this also refills the in-memory store after a restart). Old collections stay on disk until
  the project is deleted.
- **BREAKING. Changed numbers:** `fan_in`, `fan_out` and `called_by` now count non-guess CALLS and REF
  edges, so they differ from earlier snapshots (more callbacks and nested functions, no guessed
  callers). Risk scores do not use them and are unchanged.
- **BREAKING. SQLite is single-process:** the server now refuses to start when another process already serves the same SQLite database (`uvicorn --workers`, gunicorn, a second `axiom serve`), with `WEB_CONCURRENCY` > 1, and the Helm chart rejects `replicaCount` > 1 with a SQLite `databaseUrl`. Use PostgreSQL for more than one process.
- **BREAKING. GitHub Action:** an incomplete scan (exit 2) fails the job even with `block-on-high-risk: false`. This is intended.
- **BREAKING. `axiom check`:** (and `insights`, `deadcode`, `impact`) exits 2 and lists the files (text, JSON `failed_files`, SARIF) when any file could not be scanned; BOM files get verified patches; an internal patch-generator failure now raises instead of reading as clean.
- **BREAKING. Unknown `edge_types`** on `GET /graph/{id}` and `/subgraph` now return 422 instead
  of being ignored.
- **Anchored imports:** relative imports keep their level (`from ..b import f`, `./x`), tsconfig
  `paths`/`baseUrl`, `go.mod` and the Rust crate root (`crate::`, `super::`, `self::`) decide which
  file is meant; other bare JS specifiers are external. Inherited methods follow C3 method
  resolution order, and nothing inherited past an unresolved base is `exact`. `module.name` no longer links to
  a same-named method of some class in that module.
- **Call resolution:** base classes resolve through imports; receivers are typed by annotation or
  by a constructor all their bindings agree on; monorepo imports pick the nearest module and
  Python/Java imports must match the whole module path; parameters, locals and local imports
  shadow; `mod.py` / `index.py` are ordinary Python modules; `Foo()` / `new Foo()` link to
  `__init__` / `constructor`.
- **Change:** `POST /insights/{id}/impact` takes `base` (git ref) and then selects like
  `axiom impact`; without it a changed source file returns `run_all` with a `reason`. The
  extension sends `HEAD`.
- **Upgrade note (remote Chroma):** names derived from string literals (test titles, string keys, routes) are no longer stored in vector metadata. Run one workspace analysis per project after upgrading so existing records are overwritten.
- **Dashboard:** server-paged tables, neighbourhood graph with click to expand, deep links, breadcrumbs, keyboard
  shortcuts (`?`), code-split pages fetched on nav hover. See `dashboard/PERF.md`.
- **Insights:** computed once per graph version and prepared right after an analysis; all tabs and the summary share
  the results. New `GET /graph/{id}/overview` serves the overview page in one request.
- **Embedding cache:** vectors are cached in `$XDG_CACHE_HOME/axiom/embed` (or `$AXIOM_CACHE_DIR/embed`), shared by
  the server and `axiom search`, capped at 200 MB. A model that is not pulled is named in the log, the search
  response (`hint`), the CLI and the dashboard.
- **Background indexing:** after a model switch the graph and health are published first; missing vectors are filled
  in afterwards without holding the project lock.
- **File discovery:** .gitignore and .git/info/exclude are respected (the global `core.excludesFile` is not, so results
  match across machines); stray nested repositories inside a work tree are skipped, registered submodules are walked
  with their own rules, and the skipped counts are logged. Discovery has one 60 s git budget.
- **Git timeout:** every git call made by `axiom check --base` is capped at 60 s; a timeout exits 2 (fails closed).
- **Analysis:** files that could not be read or parsed are listed in the job result (`failed_files`), the live messages and a dashboard note. A filesystem without file locks now gets its own startup error. The VS Code extension waits for a failed backend candidate to exit before trying the next.
- **Speed:** receivers are typed only when a type written for them could produce an edge, and
  the CLI pauses cyclic garbage collection while it scans files and builds the graph.
- **Gate:** `scripts/eval_callgraph.py` checks call and reference precision and recall against
  jedi in CI.

### Removed
- **BREAKING. Removed: `scripts/analyze.py`, `scripts/demo.py` and `Embedder._embed_fallback`.** Use
  `axiom check` for one-off analysis.
- **BREAKING. Removed: the experimental GNN.** On 110 held-out repos of real fix commits it scored ROC-AUC
  0.673 against 0.706 for the rule score and 0.717 for logistic regression on the same features, so
  it did not earn its code or its torch dependency. Gone: `axiom/ml`, `scripts/train_gnn.py`, the
  `ml` extra, `gnn_risk` in the API and dashboard. `AXIOM_GNN_WEIGHTS` is ignored with a warning.
  Numbers and limits: `eval/cve/README.md`. `scripts/build_cve_dataset.py` stays.
- **BREAKING. Removed: `SEMANTICALLY_SIMILAR` edges** and `AXIOM_SEMANTIC_EDGES` (now ignored). Against near-clone pairs they
  reached precision 0.17 (recall 0.22) with the default model on source text and 0.12 on descriptors, and no cut-off
  got to 0.9: embeddings do not separate near-copies from merely related code. Stored graphs still load; the edges
  are dropped.

### Fixed
- **Fix (dashboard):** a checkbox whose state lives in the URL (for example "Include tests") no longer snaps back for a
  frame after a click.
- **Fixed:** `axiom serve` dropped every INFO log line and ignored `AXIOM_LOG_LEVEL` (a lowercase value crashed
  `--reload`). `/impact` no longer keeps a parser and a compiled query per request thread.
- **Fixed:** server analysis of larger projects dropped files at random ("the parser is already in use"); each parse
  thread now has its own tree-sitter parser. Re-run a workspace analysis after upgrading.
- **Fewer false positives:** `innerHTML`/`document.write` with only literal text is no longer
  reported. Corpus precision 0.85 -> 0.96, recall 1.00 (`eval/PRECISION.md`).
- **Fix:** a model that is not pulled no longer makes the client treat Ollama as pre-0.3.4 for the rest of the process.
- A vector stored late by another process or replica is now detected by its content hash and redone.
- **Fix:** test impact (`axiom impact`, `/insights/{id}/impact`) sets `run_all` when any changed
  function has no reaching test, even if a tested function shares its file. Changed constants-only
  modules now run everything; changed test files select their own tests. Deleted source files,
  conftest.py and changes to any non-documentation file (config, lockfiles) run everything, as do
  vanished functions and module-level code that differs from the base revision.
- **Fix:** test impact treats tool-directive comments as code, runs everything for a module-level
  change in an imported test file or an oversized old file, and the extension sends untracked
  files. Git calls time out; borrowed git objects are refused.
- **Fix:** a disallowed project root closes the WebSocket with 4430 and a message, not 4401.

## 2.1.3 — 2026-12-11

- **Detection:** stored template injection (`template_write`: Jinja source with pasted values
  written to a file), jinja2/mako `Template(x).render()` and `from_string`, `["sh", "-c", x]`
  (`shell_c`), Django `.extra(where=...)` and `RawSQL`, DOM XSS (`dom_xss`: `location`,
  `document.referrer` or `window.name` reaching `innerHTML`/`document.write`, at the gate), Koa
  `ctx` sources and inline `ctx =>` route handlers, and Fastify `reply`.
- **Scope change:** `.c` files are now scanned (C++ grammar), so repositories with C sources
  can get new `c_unsafe_string` / `c_system` findings (`strcpy`, `sprintf`, `system`).
  Eval-corpus recall 0.98 -> 1.00 with precision 0.85 and 0 clean-repo noise.
- **Multi-hop helpers:** a helper that hands its parameter to another helper reaching a sink is
  itself a helper (same file, up to 4 calls deep; across files with `AXIOM_CROSS_FILE_TAINT`).
- **Typed graph edges:** `SEMANTICALLY_SIMILAR`, `TOUCHES_SAME_FILE`, `SHARES_SYSCALL_PATTERN` and
  `DATA_FLOWS_TO` join `CALLS`. Every call-graph analysis reads only `CALLS` edges, and snapshots
  keep each edge's type. `GET /graph/{id}` takes `edge_types` (default `CALLS`).
- **Similar functions:** `GET /api/v1/graph/{id}/function/{fn}/similar?k=5`; function detail adds
  `gnn_risk`.
- **Optional, off by default:** `AXIOM_SEMANTIC_EDGES=1` adds similarity edges (cosine >= 0.9);
  `AXIOM_CROSS_FILE_TAINT=1` follows `from pkg.mod import helper` into the helper's file for
  request-to-sink flows. The tracer reports opened paths and a syscall-category histogram for
  the runtime relation edges.
- **Patches (opt-in, off by default):** `AXIOM_LLM_PATCHES=1` lets a local Ollama model propose a
  function rewrite when no template patch verifies (same name and signature, no new finding of any
  pattern, `source: "llm"` stored and returned, loopback only and never via proxy variables, one
  call at a time within a 300 s file budget). An LLM patch is `verified` only when the property
  check passed; otherwise it is an unverified suggestion. `AXIOM_PROPERTY_CHECKS=1` (extra
  `patch-checks`) compares verified patches of pure functions with the original on generated
  inputs and un-verifies behaviour changes. It runs repository code in a limited subprocess with an
  empty environment, rejects module-attribute escapes such as `shlex.os.system`, and is skipped on
  an auth-required server.
- **Embeddings:** the 120 s timeout applies to the first Ollama request only (20 s afterwards), and
  Ollama older than 0.3.4 works through `/api/embeddings`.
- **Runtime rebuilds:** coarse bucketing of mapped runtime features stops steady-state tracing from
  rebuilding the graph on every call. Semantic edges skip hash-fallback vectors, group by provider
  and size, and reload vectors from the store after a restart.
- **Graph neural network (optional):** `axiom/ml` (RiskGNN, features, guarded inference) and
  `scripts/train_gnn.py`. Set `AXIOM_GNN_WEIGHTS` to a checkpoint to add `features["gnn_risk"]`
  beside the rule-based score. Risk scores never change, and without the setting nothing changes.
- **Dashboard:**
  - A folder picker replaces typing absolute paths. It uses the new `GET /api/v1/fs/dirs`, which
    lists folders only, inside the allowed roots or your home folder.
  - An honest overview: "No security risks found" plus "Most complex functions" with plain
    reasons, instead of a "Highest risk" list of 0.15 scores.
  - A "Why this score" breakdown per function, with every contribution, why it matters, the fix,
    and the taint verdict. Function detail exposes `risk_breakdown` and `taint`.
  - An Obsidian-style graph: neutral nodes sized by connections, colour only for medium/high
    risk, hover neighbourhood focus, labels when zoomed, and a legend. Orphan nodes and small
    islands no longer drift away and shrink the view.
- **Test code no longer crowds the risk list.** The dashboard, the API and the VS Code sidebar
  hide functions in test/fixture files and leave them out of the health score and risk counts,
  matching `axiom check`'s default. They are still scanned, so test callers keep code alive in
  dead-code analysis. Use the Graph page's **Include tests** toggle, or `?include_tests=true`, to
  see them.

## 2.1.2 — 2026-12-10

- **VS Code Marketplace:** the extension is published as `LokiPrathvi.axiom-intelligence`
  through trusted publishing (GitHub OIDC), so no token is stored.
- **New icon:** a black-and-white magic-circle sigil with a gothic L, plus a matching
  sidebar icon.

### Security (from a full-project review)
- **`.env` hardening:** a `.env` file in the working directory can no longer set the bind address,
  auth switch, allowed hosts/roots or JWT key paths; those come only from the real environment.
- **Bind guard:** a non-loopback bind without allowed roots or RS256 keys is refused (503).
- **Login:**
  - Password checks run off the event loop.
  - Unknown emails take the same time as wrong passwords.
  - The login limit is now per IP *and* email (migration `0007`).
- **WebSocket:** no longer accepts `?token=` (tokens leaked into logs). Clients authenticate with
  the first frame.
- **eBPF tracer:** refuses to start without `AXIOM_EBPF_TOKEN`.
- **VS Code extension:** no longer runs a workspace `.venv` unless you enable
  `axiom.useWorkspaceVenv`, and is disabled in untrusted workspaces.

### Fixes
- **Dashboard:**
  - New **Add project** form for first runs.
  - "Nothing analyzed yet" instead of "Not found".
  - A stale stored project is replaced.
  - Patches no longer leak between functions.
  - The risk chart uses the full health counts.
  - A blocked live-update connection explains why.
- **Extension:**
  - Correct Marketplace README.
  - The status bar opens the sidebar.
  - The backend DB lives in extension storage.
  - Saves never pop errors or auto-start the server.
  - Clear "backend unreachable" messages.
  - Risk colours match the dashboard (0.7/0.4).
  - The sidebar refreshes after a rescan.
  - TSX/JSX/Java/Rust are analysed on save.
- **API:** graph/health for an un-analysed project return 409. `127.0.0.1` dashboard origins are
  allowed.
- **Analysis engine** (13 review findings, each with a regression test):
  - For non-Python languages, every call to a sink is checked for taint, not just the first one.
  - English messages like `"Update failed: %s"` are no longer flagged as SQL.
  - SQL held in module constants (`execute(Q % request...)`) is tracked.
  - Non-ASCII file names can no longer slip past `--base` gating.
  - The minified-bundle skip applies to JS/TS only and is reported (`skipped_vendored_files`).
  - A Python call to an unimported name no longer links to same-named functions in other files.
  - Names referenced in files with no functions (Django `urls.py`) keep code alive.
  - Two regexes no longer slow down badly on long input.
- **Safer verified patches:**
  - Shell commands become an argv list, with each value one argument.
  - `executable=` and `executescript` are never auto-patched.
  - Secrets move to `os.environ["X"]` and fail closed when unset.
- **Performance:** eBPF runtime mapping is linear. Concurrent analyses are bounded so Postgres
  never runs out of connections.
- **Docs:** removed outdated SETUP, PUBLISHING and PRD docs. The README and ARCHITECTURE describe
  the current taint analysis. New `docs/DEMO.md`.

## 2.1.1 — 2026-12-01

First GitHub Release with downloadable builds; it also contains every 2.1.0 change (see CHANGELOG.md).

- **Benchmark:** PyGoat and NodeGoat added to `eval/corpus.yaml`. Across 5 vulnerable apps:
  recall 0.98, precision 0.85; clean repos still give 0 gate findings. Known misses: stored
  SSTI via a written template file. Known false positives: sub-gate DOM-XSS hits in browser
  JS, a sanitised lock-file path, and a Gruntfile shell command.
- **New detections:** SQL f-strings with inner quotes of the other kind; Pillow
  `ImageMath.eval`; SAX `setFeature(feature_external_ges, True)` (XXE); Mongo `$where` with
  template interpolation.
- **Fewer false alarms:**
  - Server-set account fields (`request.user.id`, `.is_staff`, ...) are not attacker input.
  - `redirect(url_for("view"))` / `reverse("view")` with a constant route is not an open redirect.
  - `send_from_directory` is flagged for a user-chosen directory, or a user-chosen filename
    under the app root; otherwise werkzeug's `safe_join` protects the filename.
  - Validation messages (`passwordError = "..."`) are not secrets.
- **Release workflow:** each `v*` tag publishes a GitHub Release (wheel, sdist, `.vsix`) and
  pushes `ghcr.io/<owner>/axiom`. PyPI and Marketplace jobs are opt-in (see PRODUCTION.md).
- **VS Code extension:** new full-colour icon and a more detailed sidebar scepter.
- Helper sinks: `helper(**{'u': ...})` / `helper(**d)` with a local dict literal feed only the
  keys that carry request data. Parenthesised module-level lambdas are named; `x = 1, lambda ..`
  no longer names the lambda `x`.

## 2.1.0 — 2026-12-01

### Accuracy
- **XSS fails the gate** (severity 0.65 → 0.75) when request data reaches HTML. It is flagged
  only when an HTML literal and request data meet in one string-building step (f-string, `%`,
  `+`, `.format`, `''.join`). HTML escapers count as safe for XSS only (`escape`,
  `conditional_escape`, `format_html`, `bleach.clean`, `Markup(...).format`, JS `escapeHtml`,
  `encodeURIComponent`, `parseInt`). `<int:>`/`<float:>`/`<uuid:>` route params and
  `request.method` are not tainted. Open redirect stays at 0.6 (reported, not gating).
- **Test fixtures:** credential literals in test/fixture files are no longer reported as
  hardcoded secrets or patched.
- **Express inline handlers:** `app.get('/x', (req, res) => ...)` is analysed as its own
  function, `GET /x`, and dead-code analysis treats it as an entry point.
- **Module coupling** counts imports as well as calls.
- **Helper sinks (Python, same file):** a function that passes request data to a helper whose
  parameter reaches a sink now gets that sink, e.g. `FETCH = lambda u: urlopen(u)` then
  `FETCH(request.args["u"])` is SSRF. Matching is by plain-name call and parameter position.
  Module-level `NAME = lambda ...` assignments are analysed as functions.
- **Fewer false alarms:** `jwt.encode(...)` output (base64url) is safe in headers;
  helpers that validate their input (`is_safe_url`, `x in ALLOWED`) don't pass sinks on;
  HTTP-client callbacks (`$.get`, `axios.get`, ...) are not routes.
- Benchmark: recall 0.97 → 1.00 and precision 0.94 → 1.00 on the vulnerable apps, still 0
  gate findings on click, requests and express.

### Operations
- **Login rate limiting is shared across replicas.** Attempts are stored in the new
  `login_attempts` table (migration `0006`), so every API replica enforces the same 10/min
  per-IP limit. Run `axiom migrate` when upgrading.

### Performance
- Django `axiom check --include-tests` on 1 CPU: 21.4 s → 9.1 s. A precise `unchecked_null`
  prefilter skips the AST context on ~95% of files, with identical output.

## 2.0.0 — 2026-11-30

### Breaking changes
- **Function IDs changed.** IDs are now `sha256(file, qualified name, ordinal)` and no longer
  include line numbers, so they stay stable when code moves. Re-scan existing projects
  (`POST /api/v1/analyze/workspace`).
- **`POST /api/v1/auth/refresh`** takes a JSON body `{"refresh_token": ...}` instead of a query
  parameter. Refresh tokens are single-use and rotate on every refresh.
- **Patch generation:** `POST /api/v1/patches/{project}/generate` takes a JSON body
  `{"file_path": ...}`, which must be inside the project root.
- **WebSocket auth:** send `{"type":"auth","token":...}` as the first frame. `?token=` still
  works. Refresh tokens are rejected (close code 4401), as are foreign projects (4404) and
  foreign `Origin`s (4403).
- **Secure by default:** the server binds to 127.0.0.1. A non-loopback bind requires
  `AXIOM_AUTH_REQUIRED=true`, RS256 keys and `AXIOM_ALLOWED_ROOTS`. Override with
  `AXIOM_ALLOW_INSECURE=true` only if you accept the risk.
- **Bundled GNN weights removed.** Risk scoring is transparent: calibrated security-signal
  severities plus capped complexity, explained by `risk_breakdown`.
- **Python grammars:** `tree-sitter-languages` is replaced by per-language grammar wheels, which
  work on Python 3.11–3.14.

### Security
- Ownership checks on every project route and on the WebSocket. Foreign IDs return 404.
- File paths are confined to the project root, including against symlink escapes. Arbitrary
  file reads are no longer possible.
- API keys (`axk_…`, `Bearer` or `X-API-Key`) now authenticate, can be listed and revoked, and
  can be scoped to a project.
- Trusted-host check (blocks DNS rebinding) and a bind guard that checks the real listen address.
- GitHub OAuth `state` is bound to a cookie. Sign-ups are gated by
  `AXIOM_GITHUB_ALLOWED_USERS`/`_ORGS`.
- SQLite foreign keys are enforced, and deletes cascade.
- Raw source is never sent to non-loopback embedding providers or stored in Chroma metadata.
- The eBPF tracer is loopback-only, uses a shared token, and traces only your uid by default.

### Accuracy
- **Blast radius:** now follows callers (upstream), includes only reachable functions, and
  reports only real paths.
- **Saving a file:** merges that file into the project graph instead of replacing the whole
  graph. Deleted and renamed files are removed.
- **Parsers:** correct grammar for `.tsx`/`.jsx`, real C++ names, and new Rust and Java support.
  Methods get qualified names.
- **Call resolution:** receiver-aware (`self`, imports, constructors). Built-in method names
  like `.get()` and `.count()` no longer create false edges.
- **Risk signals:** ignore comments and string data, and use word boundaries.
- **Patches:** minimal AST edits. A patch is marked `verified` only when the file compiles, the
  finding is gone and nothing else changed. SQL fixes are verified only when the database
  driver is known.

### New
- **`axiom check`:** an offline PR gate. Supports diffs against `--base`, the formats
  `text`/`json`/`sarif`/`github`, test exclusion, `--exclude` and `.axiomignore`.
- **GitHub Action:** rewritten around `axiom check`, with SARIF upload to code scanning.
- **Persistent graphs:** graphs are stored in the DB and survive restarts. Re-analysis is
  incremental, keyed on content hash.
- **Live updates:** the dashboard and the VS Code extension update over the WebSocket
  (progress, health, failures).
- **Dashboard:** Barnes-Hut graph, search and risk filter, a function panel (callers, callees,
  signals, blast radius) and patch diffs.
- **VS Code extension:** real `Show Blast Radius` and `Analyze Workspace` commands, request
  timeouts and backend lifecycle fixes.
- **Endpoints:** `/ready`, `GET /api/v1/analyze/jobs/{id}`,
  `GET /api/v1/graph/{project}/function/{id}`.

### Performance
- Graph build is O(V+E): 10k functions take about 0.5 s. Blast-radius queries take about 0.02 ms
  on a typical repo and are cached.
- `axiom check` no longer imports the server stack.

### Platform
- Dependencies upgraded (FastAPI, SQLAlchemy 2.1, React 19, Vite 8, Tailwind 4, TypeScript 7).
- The wheel ships its migrations and the eBPF source. CI runs Python 3.11–3.13 with an 80%
  coverage gate.
- Non-root Docker image. The Helm chart runs a single replica with a migration Job and
  secrets in a Secret.
