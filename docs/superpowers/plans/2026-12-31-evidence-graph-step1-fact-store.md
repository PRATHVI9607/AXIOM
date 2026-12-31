# Evidence graph step 1: fact store and provider interface

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the fact model, the fact store and the provider interface. The built-in providers
wrap today's parser, resolver and taint outputs. Nothing about behaviour changes.

**Architecture:** A new package, `axiom/facts/`. Providers turn the existing `ParsedFunction`
list and `IntentGraph` into `Fact`s. A `FactStore` indexes them by kind, subject, object and
file. In this step the store is derived on demand from data AXIOM already holds, so the
snapshot format and the default analysis path are unchanged. Step 2 is the first consumer.

**Tech stack:** Python 3.11+, dataclasses, stdlib only.

**Spec:** `docs/superpowers/specs/2026-12-31-evidence-graph-design.md` (Design §1–§3, rollout step 1).

## Global constraints

- No behaviour change:
  - golden output (`tests/unit/test_bench_equivalence.py`) is identical;
  - eval_corpus stays at precision ≥0.957, recall 1.00, 0 noise;
  - Django single-CPU time changes by no more than +3%.
- No new dependency.
- No snapshot or schema change in this step.
- Type hints everywhere, a docstring on every public function, and the first line of each new
  file is a one-line comment. black, isort, ruff and mypy must be clean.
- Coverage stays ≥80% (93% today).
- Run heavy jobs in `systemd-run --user --scope -p MemoryMax=3G --unit=axiom-facts-<name>`.

## Review focus

1. **Duplicate qualified names in one file.** Ids carry an ordinal (`function_id(..., ordinal)`).
   Each `defines` fact must use `fn.id`, never the qualified name. Test: two `def f` in one file
   give two distinct `defines` facts.
2. **Dangling edges from old snapshots.** An edge whose endpoint is not in `graph.nodes` must
   never crash the build. Skip it and count it in `FactStore.skipped`. Test: a graph with one
   dangling edge.
3. **Memory on large graphs.** Django has about 33k functions and about 200k edges. Facts use
   `__slots__` and shared `attrs`. Test: 30k synthetic functions build within 2 s and the store
   stays under 150 MB (tracemalloc run in a subprocess, as `test_coverage_select` does).
4. **Replacing a file whose functions moved or were renamed.** `replace_file` drops every fact
   whose `file` matches, including facts where the file's functions are the object of an edge
   from another file. Test: edges into a replaced file are dropped from the store, and the
   rebuild restores them.
5. **Unusual paths.** Unicode, spaces and Windows-style separators in `file_path`. Store keys
   are the exact `file_path` string, with no normalisation. Test: round trip.

---

### Task 1: The fact model

**Files:**
- Create: `axiom/facts/__init__.py` (re-exports only)
- Create: `axiom/facts/model.py`
- Test: `tests/unit/test_facts_model.py`

**Interfaces:**
- Produces:
  - `KINDS: frozenset[str]`, which is exactly
    `{"defines", "calls", "refs", "imports", "decorates", "registers", "flows", "spec", "guards", "executes", "clone_of", "changed_in"}`.
  - `TIERS = ("bare", "boosted")`.
  - `@dataclass(frozen=True, slots=True) class Fact`, with fields:
    - `kind: str`, `subject: str`, `object: str`;
    - `provider: str`, `provider_version: str`;
    - `tier: str = "bare"`, `confidence: str = "exact"`;
    - `file: str = ""`;
    - `attrs: tuple[tuple[str, str | int | float | bool], ...] = ()`.

    `__post_init__` raises `ValueError` when the kind is not in `KINDS`, or the tier is not in
    `TIERS`.
  - `Fact.to_dict() -> dict[str, Any]` and `Fact.from_dict(d) -> Fact`.
  - `Fact.attr(name: str, default=None)`.
  - `@dataclass(frozen=True, slots=True) class Claim`, with fields `kind: str`,
    `subject: str`, `verdict: str`, `band: str`, `evidence: tuple[Fact, ...]` and
    `missing: tuple[str, ...]`.

- [ ] **Step 1: Write failing tests.**
  - `test_fact_round_trips`: `Fact.from_dict(f.to_dict()) == f` for a fact with attrs.
  - `test_unknown_kind_rejected`: `pytest.raises(ValueError)` for `kind="bogus"`.
  - `test_unknown_tier_rejected`.
  - `test_fact_is_hashable`: a set of 2 equal facts has length 1.
  - `test_attr_lookup`: `f.attr("line") == 12`, and `f.attr("x", 0) == 0`.
- [ ] **Step 2:** Run `.venv/bin/pytest tests/unit/test_facts_model.py -q`. It must fail with an
  ImportError.
- [ ] **Step 3:** Implement `axiom/facts/model.py` as specified above.
- [ ] **Step 4:** Run the tests. They pass.
- [ ] **Step 5:** Commit: `feat(facts): fact and claim model`.

### Task 2: FactStore

**Files:**
- Create: `axiom/facts/store.py`
- Test: `tests/unit/test_facts_store.py`

**Interfaces:**
- Consumes: `Fact` (Task 1).
- Produces: `class FactStore`, with these members:
  - `add(facts: Iterable[Fact]) -> None`;
  - `replace_file(file: str, facts: Iterable[Fact]) -> None`, which drops every fact with
    `fact.file == file`, plus every fact whose `object` is a subject defined in that file, then
    adds the new facts;
  - `by_kind(kind: str) -> list[Fact]`;
  - `outgoing(subject: str, kind: str | None = None) -> list[Fact]`;
  - `incoming(object: str, kind: str | None = None) -> list[Fact]`;
  - `files() -> set[str]`;
  - `version: int`, which goes up by one on every `add` or `replace_file`;
  - `skipped: int`;
  - `__len__`;
  - `to_dict() -> dict[str, Any]` and `from_dict(d) -> FactStore`.

  Indexes are dicts of lists keyed by kind, subject, object and file.

- [ ] **Step 1: Write failing tests.**
  - `test_outgoing_and_incoming_by_kind`.
  - `test_replace_file_drops_only_that_file`.
  - `test_replace_file_drops_edges_into_its_functions` (Review focus 4).
  - `test_version_bumps`.
  - `test_round_trip_keeps_len_and_queries`.
  - `test_unusual_paths_round_trip` (Review focus 5).
  - `test_duplicate_adds_are_ignored`: adding the same fact twice leaves `len` at 1.
- [ ] **Step 2:** Run the tests. They fail.
- [ ] **Step 3:** Implement `FactStore`.
- [ ] **Step 4:** Run the tests. They pass.
- [ ] **Step 5:** Commit: `feat(facts): indexed fact store`.

### Task 3: The provider interface and built-in providers

**Files:**
- Create: `axiom/facts/providers.py`
- Test: `tests/unit/test_facts_providers.py`

**Interfaces:**
- Consumes:
  - `ParsedFunction` (ast_service);
  - `IntentGraph`, `GraphEdge` and the edge-type constants `CALLS`, `REF` and
    `DATA_FLOWS_TO` (gnn_service);
  - `rules_hash()` (scan_cache);
  - `Fact` (Task 1).
- Produces:
  - `class Provider(Protocol)`, with `name: str`, `tier: str`, `def version(self) -> str` and
    `def facts(self, functions: Sequence[ParsedFunction], graph: IntentGraph) -> Iterator[Fact]`.
  - `SyntaxProvider` (name `"syntax"`) emits:
    - `defines` (file → `fn.id`, with attrs `start_line`, `end_line`, `class_name`, `language`);
    - `imports` (`fn.id` → dotted target, with attr `name`);
    - `decorates` (decorator text → `fn.id`).
  - `ResolverProvider` (name `"resolver"`) maps each `CALLS` edge to `calls` and each `REF`
    edge to `refs`. Both have `confidence` = the edge confidence and attrs `weight`.
  - `TaintProvider` (name `"taint"`) emits:
    - `flows` from `DATA_FLOWS_TO` edges;
    - `spec`, one per entry in `node.features["signals"]` (subject = node id, object = signal
      name);
    - for each `node.features["taint"]` entry, a `flows` fact with attrs `source` and `kind`.
  - `BUILTIN: tuple[Provider, ...] = (SyntaxProvider(), ResolverProvider(), TaintProvider())`.
  - Every provider's `version()` returns `rules_hash()`. Its `tier` is `"bare"`.
  - Each fact's `file` = the `file_path` of its subject function.
  - Dangling edges (an endpoint missing from `graph.nodes`) are skipped, and the count is
    returned through the store (Task 4).

- [ ] **Step 1: Write failing tests** on a 3-function graph built with
  `GNNService().build_graph` (or whatever the class exposing `build_graph` is called; check
  gnn_service.py:1377).
  - `test_syntax_defines_every_function`: the count equals the number of functions, and two
    `def f` in one file give 2 distinct subjects (Review focus 1).
  - `test_resolver_mirrors_call_edges`: the set of `(subject, object, confidence)` equals the set
    built from the graph's `CALLS` edges.
  - `test_taint_mirrors_signals`.
  - `test_dangling_edge_is_skipped_not_raised` (Review focus 2).
- [ ] **Step 2:** Run the tests. They fail.
- [ ] **Step 3:** Implement the providers. They read only from public fields, never private ones.
- [ ] **Step 4:** Run the tests. They pass.
- [ ] **Step 5:** Commit: `feat(facts): provider interface and built-in providers`.

### Task 4: Building a store, plus the equivalence and performance proof

**Files:**
- Create: `axiom/facts/build.py`
- Test: `tests/unit/test_facts_build.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces:
  - `build_store(functions: Sequence[ParsedFunction], graph: IntentGraph, providers: Sequence[Provider] = BUILTIN) -> FactStore`;
  - `graph_edges(store: FactStore) -> list[GraphEdge]`, which rebuilds `CALLS`, `REF` and
    `DATA_FLOWS_TO` edges from the facts.

- [ ] **Step 1: Write failing tests.**
  - `test_golden_edges_round_trip`: on the golden fixture project used by
    `tests/unit/test_bench_equivalence.py`, take the multiset of
    `(source, target, type, confidence)` from `graph_edges(build_store(fns, g))`. It must equal
    the same multiset taken from `g.edges`, restricted to those three types.
  - `test_large_graph_builds_fast_and_small`: 30k synthetic functions, using the `synth` helper
    in `tests/unit/test_insights_perf.py`. The build takes under 2.0 s. Peak tracemalloc in a
    subprocess is under 150 MB (Review focus 3).
  - `test_default_analysis_does_not_build_facts`: patch `build_store` to raise, then run
    `AnalysisWorker` on a tiny project. It still succeeds, so nothing calls the store yet.
- [ ] **Step 2:** Run the tests. They fail.
- [ ] **Step 3:** Implement `build_store` and `graph_edges`.
- [ ] **Step 4:** Run the tests. They pass.
- [ ] **Step 5: Run the full gates.** Every gate must be green with the same numbers as main:
  - `.venv/bin/pytest --cov=axiom --cov-fail-under=80`;
  - ruff, black, isort and mypy;
  - `scripts/eval_corpus.py` (0.957 / 1.00 / 0);
  - the golden test.
- [ ] **Step 6:** Commit: `feat(facts): build a fact store from the graph, proven equivalent`.
