# Evidence graph: AXIOM's next core architecture

Date: 2026-12-31. Status: draft, awaiting owner approval.

## Intent

AXIOM should be the most trustworthy tool in four moments:

1. **Before a change merges** (`axiom check`, the GitHub Action). It answers four questions:
   what does the diff break upstream, does it add a vulnerability, which tests must run, and
   what is the verified fix?
2. **While editing** (VS Code). Risk and blast radius update within 1 s of each save.
3. **Auditing a repo.** Vulnerabilities, dead code, clones and hotspots, ranked.
4. **Understanding code** (the dashboard). Search, call paths, and "what does this touch".

The owner's measure of success is that every metric AXIOM publishes is high, real and measured
on held-out data. No fakes, no synthetic data, no circular oracles.

## Why the architecture has to change

Each feature is its own pipeline today:
- risk and taint live in `gnn_service.py` and `taint.py`;
- blast radius lives on the `IntentGraph`;
- dead code and clones live in `insights.py`;
- test selection lives in `static_select.py`, with its own facts cache, and `coverage_select.py`;
- search lives in `embed_service.py`.

Each one re-derives the same facts with its own heuristics, and each fails on the same gaps:
decorators, dynamic names and receivers of unknown type. Runtime evidence (coverage, eBPF)
barely reaches them. Nothing compares AXIOM's predictions with what actually happened, so
confidence bands are hand-set, not measured.

## Goals

- **One shared, incrementally maintained graph of facts.** Every fact carries its provenance
  and an evidence tier. Every feature is a query over that graph.
- **Claims carry evidence.** Every claim AXIOM makes (an edge, a vulnerability, dead code, a
  test to run, a clone) lists the facts that support it. It also lists which missing provider
  would confirm or refute it.
- **Tiers.** With zero setup AXIOM is precise and honest about its blind spots. Each optional
  provider (local LLM, pyright/tsc, coverage, eBPF) adds evidence, and so recall. Metrics are
  reported per tier.
- **History replay** (`axiom calibrate`). AXIOM replays the repo's own git history and scores
  its past predictions against real outcomes. That gives every repo its own accuracy numbers,
  and per-repo calibration of the confidence bands.
- **Speed.** Fast enough for all four moments. The editor gets sub-second incremental
  updates for a single-file edit. CI stays within today's Django single-CPU gate (no more than 3%
  slower).

## Non-goals

- A general query language for users. A Datalog-style API may come later; it is not part of
  this work.
- New languages.
- Replacing tree-sitter.

## Anti-goals (failure even if it "works")

- **False alarms.** People learn to ignore the tool.
- **Missed breaks.** A change is called safe and it is not.
- **Slowness.** People skip the tool.
- **Regressions for current users.** The API, CLI, Action and extension contracts stay
  compatible throughout the migration.

## Constraints

These are from CLAUDE.md and are not negotiable:

- Raw source never goes to a non-loopback API. LLM providers run on loopback only.
- The eBPF tracer stays a separate, privileged, loopback-only process. Without it AXIOM
  degrades gracefully.
- CPU work never runs on the event loop; use `run_in_executor` or the process pool.
- Every schema change has an Alembic migration. Async SQLAlchemy only.
- Every bug fix needs a regression test. Root-cause fixes only.
- The gates stay green after every step:
  - eval_corpus precision ≥ 0.957, recall 1.00, 0 noise;
  - coverage ≥ 80% (today 93%);
  - lint and mypy clean;
  - dashboard and extension tests pass;
  - Django speed within 3%.
- The machine is CPU-only and runs hot. Run heavy jobs inside capped `systemd-run` scopes.

## Approaches considered

- **A. Shared evidence graph (chosen).** Every fact is stored once, with its provenance, and
  features become queries. Providers plug in as evidence sources, and recomputation is
  incremental per file. This fixes the shared root cause once, serves all four moments from
  the same facts, and matches the tiered setup. The cost is a large refactor, done one step at
  a time behind today's APIs.
- **B. A Datalog engine (CodeQL style).** The rules would be very clean, but it needs a new
  engine (Soufflé is C++, and pure-Python Datalog is too slow on one CPU). Every rule would
  have to be rewritten, and speed is a high risk.
- **C. Keep the pipelines and add a shared evidence store.** Least disruption, but each gap
  would still be fixed in five places.

The owner chose A. The rollout finishes the five branches in flight, then migrates one feature
at a time.

## Design

### 1. Facts

A fact is a typed relation with provenance:

```
Fact(kind, subject, object, attrs, provider, provider_version, tier, confidence)
```

The starting kinds map onto today's data:

| Kind | Today | Example |
|---|---|---|
| `defines` | `ParsedFunction` | file → function, its span, class, decorators |
| `calls` | `GraphEdge` CALLS, with exact/import/guess tiers | f → g, tier `exact` |
| `refs` | REF edges | f mentions g as a value |
| `imports` | `ParsedFunction.imports` | module binds name → dotted target |
| `decorates`, `registers` | `decorators` | `@register` adds f to a registry |
| `flows` | taint in `taint.py` | source → sink path inside one function, or across functions |
| `spec` | sink models (`sink_models.py`) | API x is a sink, source or sanitizer for a class of bug |
| `guards` | new | sink call c is dominated by check k |
| `executes` | coverage, and eBPF via `runtime_edges` | test t ran line l; process ran function f |
| `clone_of` | MinHash clone groups | f ≈ g, with the verifier's score |
| `changed_in` | git | f was changed by commit c (fix, refactor) |
| `reads`, `writes` | new | f reads or writes shared state: a module global, a class or instance field (`self.cache`), an env or config key, an ORM model or table, a literal file path |
| `inherits` | class bases (resolver) | class C extends B; an override of B.m depends on B.m's contract |
| `uses_type` | new | f constructs, annotates with or `isinstance`-checks type T |
| `raises`, `catches` | new | f raises exception E; g catches E, so g depends on f's failure contract |
| `emits`, `listens` | new | an event, signal or hook name connects the emitter to the handlers (Django signals, EventEmitter, pytest hooks) |
| `serves`, `requests` | new | backend route `GET /api/x` and frontend `fetch("/api/x")` connect across languages |

Blast radius walks the dependency kinds as well as `calls`. A change to a writer puts its
readers at risk, and a change to a route puts its clients at risk. Each kind carries its
own confidence, and history replay decides which kinds earn a place in the default walk.

The fact table is part of the project snapshot that `graph_store` saves today, as the
`ProjectState` JSON. A new DB table is needed only for history-replay results; it gets an
Alembic migration.

### 2. Providers

A provider is a pure function from inputs to facts. It declares its inputs (file content
digests, or other fact kinds) and its version. It is cached per file content digest and
version, which generalises today's `scan_cache` key (`sha256(content) + rules_hash`).

| Provider | Tier | Inputs | Produces |
|---|---|---|---|
| syntax (tree-sitter; today's `ast_service`) | bare | file bytes | defines, imports, decorates, call sites |
| resolver (today's IntentGraph resolution) | bare | syntax facts | calls (exact/import/guess), refs, registers |
| taint and specs (today's `taint.py` and `sink_models.py`) | bare | syntax and resolver facts | flows, spec, guards |
| clone verifier (new: retrieve, then verify by AST) | bare | syntax facts | clone_of |
| history (git) | bare | repo history | changed_in |
| typed resolver (pyright or tsc, optional) | boosted | file bytes | calls tier `typed`, receiver types |
| coverage (today's `coverage_select` loader) | boosted | a recorded `.coverage` file | executes (per test) |
| eBPF (today's tracer client) | boosted | tracer stream | executes (per process) |
| LLM spec inference and verifier (local Ollama) | boosted | slices and APIs | spec (checked symbolically), verdicts |

Providers never import each other. Each one reads facts from, and writes facts to, the graph.
When a provider is missing, AXIOM degrades: the claim keeps a lower band and says which
provider would raise it.

### 3. Incremental engine

The engine works at file granularity:

- An edit changes one file's digest.
- Only the per-file providers for that file re-run.
- Cross-file derived facts (resolution, inter-procedural flows) are recomputed only for the
  dependency closure of the changed facts. That closure is found by the reverse import and
  call index the graph already keeps (`_Index`).
- Query results are memoised per graph version. This generalises today's `insight_cache`
  single-flight precompute.

The editor target is under 1 s from a single-file save to updated risk and blast radius on a
10k-function project, on one CPU.

### 4. Claims and bands

A feature returns claims:

```
Claim(kind, subject, verdict, band, evidence=[fact ids], missing=[providers])
```

- **Bands** come from a per-kind calibrated model over the evidence features, which replaces
  hand-set thresholds.
- **"High"** needs either a sound proof (for example an exact call chain) or agreement from
  two independent kinds of evidence. This is how precision stays high by default.
- **Calibration** is fitted on the CVE and benchmark data, then adjusted per repo by history
  replay.
- Today's API fields (risk score, bands, `run_all` and reasons) are derived from claims, so the
  output contracts don't change.

### 4b. Dependency graph and change impact (owner's request, 2027-01-01)

A call graph answers "who calls f". Change impact needs "who depends on what f does". The
graph is layered, with each layer zoomable in the dashboard:

1. **Module tree:** package, then module, then the imports between them.
2. **Type layer:** classes, inheritance and overrides, and `uses_type`.
3. **Function layer:** `calls`, `refs`, points-to flow of callables, and the dependency kinds
   from §1 (`reads`/`writes`, `raises`/`catches`, `emits`/`listens`, `serves`/`requests`).
4. **Statement layer, computed on demand:** a program dependence graph per function, made of
   def-use (data) and control-dependence edges, joined across functions at call sites into a
   system dependence graph (Horwitz, Reps and Binkley) with summary edges.

**Effect summaries.** Each function gets a summary computed from the statement layer and
cached per function:
- which parameters its return value depends on;
- which parameters it mutates;
- which fields, globals, config keys, tables and files it reads and writes;
- which exceptions it raises;
- its signature and return type.

**Producers and consumers (artifact nodes).** The dependency kinds are unified as one
bipartite graph. Every thing a function can produce or consume is an artifact node with a
stable key:
- a type or its fields, and a return shape;
- a state key (a field, a global, a cache key);
- a config or env key;
- a DB table or column;
- a file path pattern;
- a queue or topic, an event or signal name;
- an HTTP route plus method, and a JSON schema;
- a CLI flag.

Functions link to artifacts with `produces` and `consumes` edges, and each edge has a
confidence. A function-to-function relation "g depends on f" exists whenever f produces
an artifact that g consumes, with no call needed. This links code across languages (a
backend route and the frontend fetch), across processes (a queue producer and its worker)
and across time (a migration and the queries).

**Summary-diff impact.** Blast radius no longer means every transitive caller:
1. Compare the old and new summaries of each changed function to classify the change:
   signature, return contract, side effect, exception contract, or internal only.
2. Walk forward only along the channels that changed. A changed return contract reaches the
   callers that use the result. A changed write reaches the readers of that state. A changed
   exception reaches the handlers.
3. An internal-only change (a refactor with identical summaries) has an empty blast radius,
   unless the changed function is tested, in which case its own tests still run.

This raises precision: callers that ignore the changed channel drop out. It also raises
recall, because readers of shared state and handlers enter the walk even without a call.
History replay with real test failures measures both. Each channel keeps its place in the
default walk only if replay shows it earns it.

### 5. Features as queries

Each feature is rewritten as a query over facts, one at a time:

- **Blast radius:** reverse reachability over `calls` and `refs`, with decay. Typed and
  runtime edges add confirmed paths.
- **Test selection:** the safe mode is a sound reverse reach. It short-circuits to "run all"
  with the named reason when every test reaches a unit that computes names dynamically. The
  fast mode intersects that reach with `executes`. Its separate facts cache goes away.
- **Dead code:** no `refs` or `calls` into the code, and it is not a hook or protocol override,
  not an entry point and not registered. It is "high" only when `executes` also says the code
  never ran, if coverage or eBPF data is present.
- **Vulnerabilities:** `flows` into a `spec` sink with no `guards`, plus consistency (a missing
  guard where sibling calls have one) and known-vulnerability variants (`clone_of` against OSV
  pre-fix fingerprints). The LLM verifier is an optional confirming provider.
- **Clones:** `clone_of`, with bands from the verifier.
- **Search:** unchanged retrieval over embeddings. Results can link to facts.
- **Patches:** unchanged generation. Verification uses facts. Methods and async functions are
  included; this fixes a known bug in `_top_function`.

### 6. History replay (`axiom calibrate`)

Run it on demand, or weekly as an optional GitHub Action job. It never runs during normal
checks.

- **Input:** the last N commits (default 200, configurable), plus CI results where available
  (JUnit artifacts).
- **For each commit:** predict as it was before the commit, then compare with the outcome.
  - **Blast radius:** which callers actually changed or broke in the commit and the next k
    commits.
  - **Test selection:** which tests failed in CI, or changed alongside the code.
  - **Vulnerabilities:** commits that reference CVEs, GHSAs or security fixes. Did the
    pre-fix version get flagged?
  - **Dead code:** functions deleted as unused. Were they flagged before deletion?
- **Output:**
  - a per-repo accuracy report, per tier, with CIs;
  - per-repo calibration offsets for the bands;
  - the specific misses, each with the evidence that was missing.
- **Storage:** a new table, through an Alembic migration.
- **Honesty rule:** replay labels come from outcomes (failures, deletions, fixes), never from
  AXIOM's own output.

### 7. Measurement

- Every step reports the metrics it touches, on held-out data, per tier, with CIs. A row
  passes only if its CI lower bound reaches the target. Rows with n < 30 are marked
  "insufficient".
- The benchmarks live in `eval/` and run through `scripts/eval_all.py --check`.

## Rollout order

| Step | Content |
|---|---|
| 0 | Merge the six branches in flight: embedding/search, test selector, eval_all, CVE recall, GNN removal, and the e2e production-build fix (`afc5685`, which needs a review). |
| 1 | Add the fact store and the provider interface, wrapping today's syntax, resolver and taint code. No behaviour change. The golden outputs and eval numbers must be identical. |
| 2 | Move call graph and blast radius onto facts. Add the typed-resolver provider. This targets call-graph recall ≥ 0.90 (goal 0.93). |
| 3 | Move test selection onto facts, removing the second cache, with the safe short-circuit. |
| 4 | Move dead code onto facts, and add coverage and eBPF `executes` evidence. |
| 5 | Move vulnerabilities onto facts. Add guards/consistency, OSV variants and the optional LLM spec and verifier providers. Add the calibrated fusion. |
| 6 | Add the clone verifier provider (semantic clones). |
| 7 | Add history replay and per-repo calibration. |
| 8 | Wire editor incrementality to the extension, for the sub-second update. |

Each step is its own branch. It gets an Opus review and green gates, then merges to main.

## Decisions

### The owner's decisions

- **Targets.**
  - Core metrics (call graph, vulnerability corpus, blast radius, test-selection soundness):
    ≥ 0.90, with a goal of 0.93 or above.
  - AI-backed features (spec inference, verifier, semantic clones, search): ≥ 0.90, with a goal of 0.93 or above, where the
    metric allows.
  - Every other metric: ≥ 0.85.
  - A metric "passes" only on its CI lower bound, on held-out data.
- **Done means one of two things for every metric:** it passes, or it has an evidenced,
  published "not reached" with its miss taxonomy. Numbers are never faked to reach a target.
- **Editor updates on save,** within 1 s for a single-file save. There are no unsaved-buffer
  overlays.
- **Languages.** Python and JS/TS must hit the targets; the typed providers cover them. Go,
  Rust, Java, C and C++ keep today's behaviour, labelled "unmeasured", until each gets its own
  benchmark in a later round.
- **Tiers:** good with zero setup, best with extras installed.
- **Replay:** on demand, plus a weekly CI job.
- **Rollout:** finish the branches in flight, then migrate.

### My calls (the owner may override)

- **What counts as a sound proof for "high".** A complete taint path counts: source to sink
  over exact edges, with no sanitizer or guard. So a zero-setup taint finding can still be
  "high", and the `axiom check` gate keeps blocking what it blocks today.
- **`--threshold` keeps its meaning.** The calibrated probability is mapped so that today's
  defaults select the same findings on eval_corpus. That is an equivalence test.
- **Where calibration lives.** It is committed as `.axiom/calibration.json`, so CI needs no DB.
  The server also mirrors it in a DB table, through an Alembic migration. It is **report-only
  by default**: it changes bands and reports, never the pass/fail gate, unless the user opts in
  with `--calibrated-gate`. This keeps a diff from passing one week and failing the next.
- **Replay labels are real outcomes only:**
  - CI test results from JUnit artifacts, uploaded by the AXIOM Action;
  - security-fix commits that reference a CVE, a GHSA or an OSV advisory;
  - functions deleted in commits that say they remove unused code;
  - reverts.

  Co-change is reported separately as a labelled proxy, never as accuracy. Running old
  commits' tests is opt-in (`--run-tests`) and sandboxed. Repos with fewer than 30 labelled
  outcomes per metric get "insufficient", with no calibration.
- **Test selection.** "Run all" with a named reason is the correct answer for safe mode when no
  sound narrowing exists. Fast mode narrows with coverage. The Action defaults to fast when a
  recording exists, and to safe otherwise.

## Left to the builder

- The exact Python types for facts and claims, and the snapshot encoding (columnar or
  row-wise).
- The cache layout on disk.
- Internal APIs between providers and the engine.
- How the dependency closure is computed, provided it is correct and fits the speed gates.
