# AXIOM Architecture

This document explains how AXIOM is built and how it works, based on the code in this repository. It also covers the AI/ML ideas behind each stage.

AXIOM reads a codebase, splits it into functions, embeds each function as a vector, optionally adds live kernel telemetry from eBPF, builds a graph of functions, scores each function's risk with transparent, calibrated security signals, and predicts how a failure in one function could cascade to others ("blast radius"). Security sinks are taint-gated: a dangerous call is high risk only when request data reaches it. It can also suggest AST-verified, template-based patches for 7 common vulnerability patterns. There is no trained model anywhere in the pipeline.

---

## 1. System overview

```mermaid
flowchart LR
    %% ───────── Clients ─────────
    subgraph CLIENTS["🖥️ Clients"]
        direction TB
        VSC["VS Code Extension<br/><i>extension.ts · axiomClient.ts</i><br/>gutter risk · blast-radius view"]
        DASH["React Dashboard<br/><i>Vite · Tailwind</i><br/>Dashboard · GraphExplorer"]
        CLI["CLI<br/><i>axiom serve · axiom check</i>"]
        GHA["GitHub Action<br/><i>axiom-action</i><br/>runs axiom check, offline"]
    end

    %% ───────── API ─────────
    subgraph API["⚡ FastAPI Backend — axiom/main.py"]
        direction TB
        AUTH["auth.py<br/>GitHub OAuth · local login<br/>RS256 JWT · API keys"]
        ROUTES["REST /api/v1<br/>projects · analyze<br/>graph · patches"]
        HEALTH["/health · /metrics"]
        WS["WebSocket /ws/{project_id}<br/><i>core/websocket.py</i>"]
    end

    %% ───────── Worker ─────────
    subgraph WORKER["⚙️ Analysis Worker — workers/analysis_worker.py"]
        direction TB
        ORCH["AnalysisWorker<br/>orchestrates pipeline<br/>caches IntentGraph per project"]
    end

    %% ───────── AI/ML services ─────────
    subgraph ML["🧠 AI / ML Services — axiom/services/"]
        direction TB
        AST["1 · AST Parser<br/><i>ast_service.py</i><br/>tree-sitter → regex fallback"]
        EMB["2 · Semantic Embedder<br/><i>embed_service.py</i><br/>Ollama · OpenAI · hash fallback"]
        GNN["3 · Intent Graph + Risk<br/><i>gnn_service.py</i><br/>call graph · signal scoring"]
        PRED["4 · Failure Predictor<br/><i>predict_service.py</i><br/>damped max-product over callers"]
        PATCH["5 · Patch Generator<br/><i>patch_service.py</i><br/>7 regex rules + verify"]
        EBC["eBPF Client<br/><i>ebpf_service.py</i><br/>pulls events over TCP"]
    end

    %% ───────── Kernel ─────────
    subgraph KERNEL["🐧 Privileged process — Linux / WSL, root"]
        direction TB
        DAEMON["eBPF Daemon<br/><i>workers/ebpf_worker.py</i><br/>ring buffer · TCP :8770"]
        BPF["syscall_tracer.bpf.c<br/>openat · execve<br/>connect · setuid"]
    end

    %% ───────── Storage ─────────
    subgraph STORE["💾 Storage"]
        direction TB
        PG[("PostgreSQL / SQLite<br/>users · projects · functions<br/>jobs · patches · api_keys")]
        CHROMA[("ChromaDB<br/>function embeddings<br/>cosine HNSW")]
        SNAP[["graph_snapshots<br/>zlib JSON per project"]]
    end

    VSC -- "REST + JWT" --> ROUTES
    DASH -- "REST + JWT" --> ROUTES
    CLI --> ROUTES
    GHA -- "REST + token" --> ROUTES
    WS -. "health_update · blast_radius" .-> VSC
    WS -. "live push" .-> DASH

    ROUTES --> AUTH
    ROUTES -- "BackgroundTasks" --> ORCH
    ROUTES --> PATCH
    AUTH --> PG
    ROUTES --> PG
    PATCH --> PG

    ORCH --> AST --> EMB
    EMB --> CHROMA
    ORCH --> EBC
    EBC -- "TCP JSON" --> DAEMON
    BPF -- "perf buffer" --> DAEMON
    ORCH --> GNN
    ORCH -- "persist snapshot" --> SNAP
    ORCH --> PRED
    ORCH -- "broadcast" --> WS

    %% ───────── Styling ─────────
    classDef client fill:#1e3a8a,stroke:#60a5fa,stroke-width:2px,color:#ffffff
    classDef api fill:#065f46,stroke:#34d399,stroke-width:2px,color:#ffffff
    classDef worker fill:#78350f,stroke:#fbbf24,stroke-width:2px,color:#ffffff
    classDef ml fill:#581c87,stroke:#c084fc,stroke-width:2px,color:#ffffff
    classDef kernel fill:#7f1d1d,stroke:#f87171,stroke-width:2px,color:#ffffff
    classDef store fill:#134e4a,stroke:#2dd4bf,stroke-width:2px,color:#ffffff

    class VSC,DASH,CLI,GHA client
    class AUTH,ROUTES,HEALTH,WS api
    class ORCH worker
    class AST,EMB,GNN,PRED,PATCH,EBC ml
    class DAEMON,BPF kernel
    class PG,CHROMA,SNAP store

    style CLIENTS fill:#0f172a,stroke:#3b82f6,color:#93c5fd
    style API fill:#0f172a,stroke:#10b981,color:#6ee7b7
    style WORKER fill:#0f172a,stroke:#f59e0b,color:#fcd34d
    style ML fill:#0f172a,stroke:#a855f7,color:#d8b4fe
    style KERNEL fill:#0f172a,stroke:#ef4444,color:#fca5a5
    style STORE fill:#0f172a,stroke:#14b8a6,color:#5eead4
```

**Color key:** 🔵 clients · 🟢 API layer · 🟠 orchestration · 🟣 AI/ML · 🔴 privileged kernel code · 🩵 storage.

---

## 2. End-to-end analysis flow

This is what happens when a user runs "Analyze Workspace" from VS Code. Analysis is **incremental**: `AnalysisWorker` keeps a per-project map of file to functions plus a content hash per file, and re-parses only files whose hash changed. Single-file analysis (`POST /analyze/file`) **merges**: only that file's functions are replaced, deleted or renamed files are dropped, and the graph is rebuilt from the union. The last step persists a versioned snapshot to the DB before `health_update` is sent. WebSocket events: `analysis_started`, `analysis_progress`, `health_update`, `analysis_failed`, `blast_radius`, `runtime_events`. Offline use (`axiom check`) skips this whole pipeline: it parses, builds the graph and scores it in-process with no embeddings, DB or server.

```mermaid
sequenceDiagram
    autonumber
    actor Dev as Developer
    participant EXT as VS Code Extension
    participant API as FastAPI
    participant W as AnalysisWorker
    participant P as AST Parser
    participant E as Embedder
    participant C as ChromaDB
    participant T as eBPF Client
    participant D as eBPF Daemon
    participant G as Graph Engine
    participant WS as WebSocket

    Dev->>EXT: Analyze Workspace
    EXT->>API: POST /api/v1/analyze/workspace
    API->>API: verify JWT, load Project.root_path
    API->>W: BackgroundTasks.add_task(analyze_paths)
    API-->>EXT: 200 {job_id, status: queued}

    rect rgb(30, 58, 138)
    note over W,P: Stage 1 — Parse (thread pool)
    W->>W: collect_source_files (skip node_modules, build, minified)
    loop every source file
        W->>P: parse_file(path)
        P-->>W: ParsedFunction[] (name, lines, source, calls)
    end
    end

    rect rgb(88, 28, 135)
    note over W,C: Stage 2 — Embed
    loop every function
        W->>E: embed_text(build_prompt(fn))
        E-->>W: vector (768-d fallback, or model dim; remote providers get a source-free descriptor)
        W->>C: upsert(fn.id, vector, metadata)
    end
    end

    rect rgb(127, 29, 29)
    note over W,D: Stage 3 — Runtime fusion
    W->>T: summarize()
    T->>D: TCP connect :8770, client nonce
    D-->>T: tracer nonce + HMAC(token, "tracer") (or connection refused)
    T->>D: HMAC(token, "client", "events") + command
    D-->>T: {"events": [...]}
    T-->>W: per-process counts (empty = static-only mode)
    end

    rect rgb(6, 95, 70)
    note over W,G: Stage 4 — Graph + risk scoring (thread pool)
    W->>G: build_graph(functions, runtime)
    G->>G: nodes + CALLS edges (receiver-aware, weighted)
    G->>G: masked signal match + complexity + runtime
    G-->>W: IntentGraph with risk_score and risk_breakdown per node
    end

    W->>W: cache graph, persist snapshot (version++)
    W->>WS: broadcast health_update {score, functions, elapsed_ms}
    WS-->>EXT: live update
    EXT->>API: GET /api/v1/graph/{project_id}
    API-->>EXT: nodes + edges
    EXT->>Dev: gutter risk decorations
```

---

## 3. The AI/ML pipeline, stage by stage

```mermaid
flowchart TB
    SRC["📄 Source code<br/>.py .js .ts .go .cpp"]

    subgraph S1["Stage 1 · Structural representation"]
        TS["tree-sitter parse → AST"]
        FN["Function units<br/>id = sha256(file, qualified name, ordinal)"]
        CALLS["Call extraction<br/>identifier( ... )"]
    end

    subgraph S2["Stage 2 · Semantic representation"]
        PROMPT["Prompt template<br/>purpose · side effects<br/>pre/post-conditions"]
        VEC["Embedding vector ℝᵈ"]
        VDB[("ChromaDB<br/>cosine similarity")]
    end

    subgraph S3["Stage 3 · Behavioral representation"]
        SYS["Kernel syscalls<br/>file · net · exec · priv"]
        AGG["Per-process counts"]
    end

    subgraph S4["Stage 4 · Graph + risk scoring"]
        GRAPH["Intent graph G = (V, E)<br/>V = functions · E = CALLS"]
        MASK["Mask comments and strings"]
        SIG["Signal severities s_i<br/>(regex, per language)"]
        CX["Complexity ≤ 0.15"]
        RT["Runtime ≤ 0.1"]
        RISK["risk(v) in 0..1<br/>+ risk_breakdown"]
    end

    subgraph S5["Stage 5 · Propagation"]
        PROP["Damped max-product<br/>over callers, decay 0.85"]
        BLAST["Blast radius<br/>ranked, impact ≥ 0.01"]
        PATH["Real failure path<br/>via parent pointers"]
    end

    SRC --> TS --> FN --> CALLS
    FN --> PROMPT --> VEC --> VDB
    SYS --> AGG
    CALLS --> GRAPH
    FN --> MASK --> SIG --> RISK
    CX --> RISK
    AGG --> RT --> RISK
    GRAPH --> PROP
    RISK --> PROP --> BLAST --> PATH

    classDef s1 fill:#1e3a8a,stroke:#60a5fa,color:#fff
    classDef s2 fill:#581c87,stroke:#c084fc,color:#fff
    classDef s3 fill:#7f1d1d,stroke:#f87171,color:#fff
    classDef s4 fill:#065f46,stroke:#34d399,color:#fff
    classDef s5 fill:#78350f,stroke:#fbbf24,color:#fff
    classDef src fill:#334155,stroke:#cbd5e1,color:#fff
    class TS,FN,CALLS s1
    class PROMPT,VEC,VDB s2
    class SYS,AGG s3
    class GRAPH,MASK,SIG,CX,RT,RISK s4
    class PROP,BLAST,PATH s5
    class SRC src
```

### Stage 1 — Parsing: code as a tree ([ast_service.py](axiom/services/ast_service.py))

**ML idea: structured input representation.** Raw text is a poor input for reasoning about code. An Abstract Syntax Tree (AST) exposes the grammar: which nodes are functions, where they start and end, and what they call.

- `tree-sitter` parses Python, JavaScript/JSX, TypeScript/TSX, Go, C++, Rust and Java, using one grammar wheel per language.
- The parser walks the tree and collects nodes of types such as `function_definition`, `method_definition` and `arrow_function`.
- Each function becomes a `ParsedFunction` with an ID that survives code moving: `sha256(file, qualified name, ordinal)`. Methods get qualified names.
- Call names come from a regex over the function body. Language keywords are removed. Call resolution is receiver-aware (`self`, imports, constructors), and built-in method names such as `.get()` create no edges.
- **Fallback:** if tree-sitter is missing, per-language regexes find function headers. Each function is then given a fixed 20-line body.

### Stage 2 — Embedding: code as a vector ([embed_service.py](axiom/services/embed_service.py))

**ML idea: representation learning and semantic similarity.** An embedding model maps text to a point in ℝᵈ. Functions with similar meaning land close together, even when their names and syntax differ. Distance is cosine distance: `1 − (a·b)/(‖a‖‖b‖)`.

- Each function is wrapped in a prompt that asks for its purpose, external systems, preconditions and postconditions. The model embeds that prompt.
- Providers, tried in order: **Ollama** (`nomic-embed-text`, local) → **OpenAI** (`text-embedding-3-small`) → **hash fallback**.
- **Circuit breaker:** after the first provider failure, the run switches to the fallback. One missing Ollama does not cost N × timeout.
- The hash fallback is a deterministic SHA-256 vector of 768 dimensions. It is stable but has **no semantic meaning**. It only keeps the pipeline running.
- Vectors go into ChromaDB ([vector_store.py](axiom/services/vector_store.py)), a cosine HNSW index. HNSW (Hierarchical Navigable Small World) is an approximate nearest-neighbour graph. It finds the top-K similar vectors in roughly log time.

### Stage 3 — Runtime tracing: code as behaviour ([syscall_tracer.bpf.c](axiom/ebpf/syscall_tracer.bpf.c), [ebpf_worker.py](axiom/workers/ebpf_worker.py), [ebpf_service.py](axiom/services/ebpf_service.py))

**Idea: static and runtime fusion.** Static code shows what a function *could* do. Kernel traces show what the process *actually* did. Combining both gives the risk score a richer signal than either one alone.

```mermaid
flowchart LR
    subgraph K["Linux kernel"]
        TP1["tracepoint<br/>sys_enter_openat"]
        TP2["tracepoint<br/>sys_enter_execve"]
        TP3["tracepoint<br/>sys_enter_connect"]
        TP4["tracepoint<br/>sys_enter_setuid"]
        PERF[["BPF_PERF_OUTPUT<br/>events"]]
    end
    subgraph U["Root daemon · separate process"]
        CB["handle_event callback"]
        RING[["RingBuffer<br/>deque maxlen=10 000"]]
        SRV["TCP server :8770<br/>JSON snapshot"]
    end
    subgraph A["Unprivileged API process"]
        CLIENT["EbpfTracerClient.summarize()"]
        COUNTS["counts per comm:<br/>file · net · spawn · priv"]
        MAP["_map_runtime<br/>comm ≈ file stem → function"]
    end
    TP1 & TP2 & TP3 & TP4 --> PERF --> CB --> RING --> SRV
    SRV -- "localhost TCP" --> CLIENT --> COUNTS --> MAP

    classDef k fill:#7f1d1d,stroke:#f87171,color:#fff
    classDef u fill:#9a3412,stroke:#fb923c,color:#fff
    classDef a fill:#065f46,stroke:#34d399,color:#fff
    class TP1,TP2,TP3,TP4,PERF k
    class CB,RING,SRV u
    class CLIENT,COUNTS,MAP a
```

- The eBPF program hooks 4 kinds of syscalls and emits `{pid, tid, uid, ts_ns, etype, comm, arg}` records.
- The daemon runs as root in its **own process**. The API never loads BCC and never needs root.
- The daemon's reply carries `events` and a `histograms` map (`{comm: {category: count}}`, from the `sys_hist` BPF map); clients that read only `events` are unaffected.
- **Graceful degradation:** if the daemon is down, `fetch_events` returns `[]`. All runtime features become 0 and AXIOM runs in static-only mode.

**Tracer transport.** API/CLI and tracer prove to each other that they hold the token (HMAC
challenge-response, [tracer_protocol.py](axiom/core/tracer_protocol.py)); the token is never sent,
and each connection has a 2 s deadline with at most 64 at once (a new one evicts the oldest that has
not authenticated). Replies are not encrypted or MACed: the link is loopback, where tampering needs root. Possible future hardening: a Unix socket with file
permissions for same-host setups (TCP stays for WSL).

### Stage 4 — Intent graph and risk scoring ([gnn_service.py](axiom/services/gnn_service.py))

The file name is historical. It holds the graph (`IntentGraph`, `build_graph`) and the scorer. **There are no learned weights and no model.** Every score is explained by `risk_breakdown`.

**Graph construction.** Nodes are functions. A weighted `CALLS` edge goes from caller to callee when the call resolves by name (receiver-aware; ambiguous names are capped). The build is O(V+E).

**Edge types.** `GraphEdge.type` is one of `CALLS` (default), `SEMANTICALLY_SIMILAR`, `TOUCHES_SAME_FILE`, `SHARES_SYSCALL_PATTERN` and `DATA_FLOWS_TO`. Blast radius, dead code, cycles, hotspots, articulation points, modules, impact, fan-in/out, the graph index and the GNN features read only `CALLS` edges (`IntentGraph.call_edges()`); the other types are relations for exploration and never change a risk score. Snapshots store the type per edge; older snapshots without it load as `CALLS`. `GET /api/v1/graph/{id}?edge_types=CALLS,SEMANTICALLY_SIMILAR` chooses which types the edge list returns (default `CALLS`).

| Setting | Effect |
|---|---|
| `AXIOM_SEMANTIC_EDGES=1` | After embedding, links functions whose embeddings have cosine similarity >= 0.9 (top 3 per function, each pair stored once) as `SEMANTICALLY_SIMILAR`. Computed in an executor. |
| `AXIOM_CROSS_FILE_TAINT=1` | Extends the same-file helper-sink rule to a helper in another Python file reached through `from pkg.mod import helper` (one hop). The caller gets the sink signal as `tainted` unless the helper validates its input, and a `DATA_FLOWS_TO` edge caller -> helper is added. |
| `AXIOM_GNN_WEIGHTS=path` | Adds `features["gnn_risk"]` (see the GNN section). |

With the tracer running, `TOUCHES_SAME_FILE` joins functions mapped to different processes that opened the same path, and `SHARES_SYSCALL_PATTERN` joins those whose syscall-category histograms (file, net, process, privilege, other) have cosine similarity >= 0.8. They need the tracer's `open_paths` and `syscall_hist` fields; without eBPF no such edge exists.

**Similar functions.** `GET /api/v1/graph/{project_id}/function/{function_id}/similar?k=5` (1-20) returns `[{function_id, label, file_path, start_line, similarity, risk_score}]`, the nearest stored embeddings in the same project, excluding the function itself and ids missing from the current graph. It returns `[]` when no embedding is stored, 409 when the project is not analyzed and 404 for an unknown function.

**Signals.** Per-language regex rules (`_SIGNAL_DEFS`) carry CWE-style severity bands: critical 0.85, high 0.75-0.80, medium 0.5-0.6, low 0.3-0.4. Matching runs on source with comments masked. Rules that look at literals (SQL building, secrets, path traversal, weak hashes) must start in code, not inside a string. Credential rules use `looks_like_secret` ([credentials.py](axiom/services/credentials.py)): placeholders, URLs and identifier-like values are ignored, password names need any real literal, and token/key/secret names need a known secret format or a random-looking value.

**Taint gating** ([taint.py](axiom/services/taint.py)). Request-flow sinks (SSRF, file inclusion, open redirect, SSTI, XSS, XXE, header and NoSQL injection) are kept only if request data reaches them. Request data comes from Flask, Django and Express sources, route-handler parameters, and names assigned from them. Sanitizers cut the flow; HTML escapers count only for XSS. Other sinks (SQL, shell, eval, deserialization) are scaled down to 0.35× when their arguments are provably constant. A same-file helper whose parameter reaches a sink (`FETCH = lambda u: urlopen(u)`) passes that sink to callers that hand it request data, unless the helper validates the input.

**Combination.**

```
signal = 1 − Π(1 − s_i)                       # matched severities
risk   = min(1, signal + complexity + runtime)
complexity ≤ 0.15   (size and complexity percentile)
runtime    ≤ 0.10   (eBPF counts, 0 in static-only mode)
```

The default gate (0.7) therefore fails on high and critical findings only. Fan-in and fan-out never feed risk; they only shape blast radius. **Codebase health** = `1 − mean(risk)`.

### Stage 5 — Failure prediction: blast radius ([predict_service.py](axiom/services/predict_service.py))

The question is: if function *t* fails, which callers break, and how?

```
impact(t) = 1
impact(caller) = max over callees c of  impact(c) · 0.85 · w(caller → c)   (w capped at 1)
```

This is exact max-product propagation over **callers** (upstream), run as Dijkstra because impacts only shrink. Nodes below `min_impact` (0.01) are dropped. Each result's displayed risk is `impact · (0.5 + 0.5 · node_risk)`. Because the best parent of each node is recorded, `failure_path` is the real call chain that produced the impact, not a separate search. Results (top 10 by default) carry `hops`, `impact`, `path_ids` and a reason that names the node's matched signals. Queries are cached per graph version and take about 0.02 ms on a typical repo.

```mermaid
flowchart LR
    T(("target t")) -- "0.85" --> A["caller A<br/>impact 0.85"]
    A -- "0.85" --> B["caller B<br/>impact 0.72"]
    T -- "0.85 · w 0.5" --> C["caller C<br/>impact 0.43"]
    B -. "failure_path" .-> P["t → A → B"]

    classDef target fill:#b91c1c,stroke:#fecaca,color:#fff
    classDef hi fill:#c2410c,stroke:#fdba74,color:#fff
    classDef lo fill:#334155,stroke:#94a3b8,color:#fff
    class T target
    class A,B hi
    class C,P lo
```

*(The numbers in the diagram are illustrative.)*

---

### Stage 6 — Patch generation ([patch_service.py](axiom/services/patch_service.py))

**Approach: rule-based detection with AST-verified edits.** No ML model is used here. Each of 7 rules has a detector, a minimal rewrite and a fixed confidence value. Credential detection shares `looks_like_secret`.

| Pattern | Detects | Rewrite | Confidence |
|---|---|---|---|
| `sql_injection` | SQL keywords inside f-strings or concatenation | parameterized placeholder | 0.82 |
| `command_injection` | `shell=True`, `os.system(` | `shell=False`, `subprocess.run([...])` | 0.85 |
| `deserialization` | `pickle.loads`, `yaml.load` without a Loader | `json.loads`, `yaml.safe_load` | 0.80 |
| `path_traversal` | `open(` with `..`, `request.`, `input(`, `argv` | `realpath(join(SAFE_ROOT, basename(...)))` | 0.70 |
| `hardcoded_credentials` | credential variable = literal | `os.environ[...]` | 0.78 |
| `unchecked_null` | `.get(...).attr` | prepend a `None` guard | 0.60 |
| `race_condition` | `self.x +=` | wrap in a lock | 0.55 |

**Verification:** a patch is `verified=True` only when the patched file still compiles, the finding is gone and nothing else changed. SQL fixes are verified only when the database driver is known. Tests are not run: review every diff.

**Optional LLM patches** (`AXIOM_LLM_PATCHES=1`, model `AXIOM_LLM_PATCH_MODEL`, default `qwen2.5-coder:7b`): for a Python finding whose template patch is unsupported or unverified, a local Ollama model (`/api/generate`, temperature 0) is asked for a corrected version of the enclosing top-level function ([llm_patch.py](axiom/services/llm_patch.py)). Raw source is sent only when the Ollama URL is loopback and `AXIOM_AIR_GAPPED` is off, over an httpx client with `trust_env=False` (proxy variables are never honoured); otherwise the model is never called. Calls are serialized (one at a time), at most one per function, and stop after a 300 s budget per `generate()`. The reply must be exactly one function with the same kind, name, parameters, defaults, decorators and return annotation. Only that function's span is replaced, and the result must compile, remove the finding, keep everything else AST-identical, and add no finding of any pattern. An LLM candidate is `verified` only when the property check below returns `passed`; otherwise it is returned as an unverified suggestion marked "needs review". `Patch.source` (`template` or `llm`, migration 0008) is stored and exposed as `PatchOut.source`.

**Optional property check** (`AXIOM_PROPERTY_CHECKS=1`, needs the `patch-checks` extra for `hypothesis`; a missing install is logged once and the check is skipped): a verified patch of a pure top-level function with `int`/`str`/`bool`/`float`/`list[str]` parameters is compared with the original on 50 generated inputs (results and exception types) ([property_check.py](axiom/services/property_check.py)). It executes analysed repository code, so it is a single-user local feature and is skipped when `AXIOM_AUTH_REQUIRED` is true. Purity is checked on the AST: a module member may be used only if its full dotted name is on an allowlist (`math.*`, `json.dumps`, `hashlib` digests and similar), so `shlex.os.system` or `json.codecs.open` are rejected; `open`, `eval`, globals and dunder access are rejected too. The child runs `python -I -S -B` with an empty environment, a temp working directory, its own session, a 5 s wall limit and POSIX limits on memory (512 MB), processes (none), file size (zero), open files (32) and CPU. Network is not blocked. The outcome is stored as `test_results["property_check"]` (`passed`, `failed` or `skipped`); `failed` clears `verified`.

---

## 4. Resilience: every stage has a fallback

```mermaid
flowchart TB
    subgraph PRIMARY["Primary path"]
        P1["tree-sitter"]
        P2["Ollama / OpenAI"]
        P3["ChromaDB HTTP"]
        P4["eBPF daemon"]
        P6["PostgreSQL"]
    end
    subgraph FALLBACK["Fallback path"]
        F1["regex parser"]
        F2["SHA-256 pseudo-embedding"]
        F3["in-process EphemeralClient<br/>or disabled"]
        F4["static-only mode<br/>runtime features = 0"]
        F6["SQLite .axiom/axiom.db"]
    end
    P1 -- "import fails" --> F1
    P2 -- "unreachable → circuit breaker" --> F2
    P3 -- "heartbeat fails" --> F3
    P4 -- "connection refused" --> F4
    P6 -- "default URL" --> F6

    classDef p fill:#065f46,stroke:#34d399,color:#fff
    classDef f fill:#78350f,stroke:#fbbf24,color:#fff
    class P1,P2,P3,P4,P6 p
    class F1,F2,F3,F4,F6 f
```

The goal: `pip install axiom && axiom serve` works on a laptop with none of the optional services running.

---

## 5. Data model

```mermaid
erDiagram
    USERS ||--o{ PROJECTS : owns
    USERS ||--o{ API_KEYS : has
    PROJECTS ||--o{ FUNCTIONS : contains
    PROJECTS ||--o{ ANALYSIS_JOBS : runs
    PROJECTS ||--o{ PATCHES : has
    FUNCTIONS ||--o{ PATCHES : "targeted by"

    USERS {
        string id PK
        string github_id
        string email
        string role
    }
    PROJECTS {
        string id PK
        string owner_id FK
        string root_path
        json languages
    }
    FUNCTIONS {
        string id PK "sha256"
        string project_id FK
        string file_path
        string function_name
        int start_line
        int end_line
        string content_hash
        float current_risk
    }
    ANALYSIS_JOBS {
        string id PK
        string project_id FK
        string type "file | function | full"
        string status
        json result
    }
    PATCHES {
        string id PK
        string project_id FK
        string function_id FK
        string pattern
        text original_code
        text patched_code
        float confidence
        bool verified
    }
    API_KEYS {
        string id PK
        string user_id FK
        string key_hash
    }
```

Schema changes go through Alembic ([axiom/migrations/versions/](axiom/migrations/versions/)), shipped inside the wheel and applied by `axiom migrate` / `axiom serve`. There is no `create_all` fallback. The intent graph is persisted per project as a zlib-compressed JSON snapshot (`graph_snapshots`, with a monotonically increasing `version`); `AnalysisWorker` keeps a per-process in-memory cache in front of it and reloads from the snapshot after a restart. Embeddings live in ChromaDB.

---

## 6. Deployment topology

**Default (free, no server to run):** `axiom check` locally or in CI via the GitHub Action, plus a local `axiom serve` on 127.0.0.1 with SQLite for the dashboard and VS Code extension. `axiom check` parses, scores and gates in-process, with no DB, embeddings or server imports. **Docker Compose and Helm are for shared servers only.**

```mermaid
flowchart LR
    subgraph DEV["docker-compose.yml"]
        API2["api 127.0.0.1:8000"]
        PG2[("postgres (internal)")]
        CH2[("chromadb (internal)")]
        API2 -- "depends_on healthy" --> PG2
        API2 -- "depends_on healthy" --> CH2
    end
    subgraph HOST["Host · Linux or WSL"]
        EB2["sudo python -m axiom.workers.ebpf_worker<br/>:8770"]
    end
    subgraph K8S["k8s/helm/axiom"]
        API3["api Deployment (1 replica, Recreate)"]
        MJ3["migrate Job (post-install / pre-upgrade)"]
        DS3[("datastores")]
        API3 --> DS3
        MJ3 --> DS3
    end
    API2 -. "TCP" .-> EB2

    classDef d fill:#1e3a8a,stroke:#60a5fa,color:#fff
    classDef h fill:#7f1d1d,stroke:#f87171,color:#fff
    classDef k fill:#581c87,stroke:#c084fc,color:#fff
    class API2,PG2,CH2 d
    class EB2 h
    class API3,DS3 k
```

---

## 7. Known limits

These matter when you judge the results.

1. **Taint is local.** Sinks are found by patterns on masked source, then gated by data flow inside the function, plus chains of same-file helpers (up to 4 calls deep) whose parameters reach the sink, and the same through explicit imports with `AXIOM_CROSS_FILE_TAINT=true`. It is not whole-program dataflow: values kept in objects or databases are not followed. Stored template injection is caught when Jinja source with pasted values is written to a file (`template_write`). Treat risk as a calibrated ranking, not a probability. Measured accuracy is in `eval/corpus.yaml` / `scripts/eval_corpus.py`: recall 1.00 and precision 0.85 over 5 vulnerable apps, with 0 gate findings on click, requests and express.
2. **Call resolution is name-based heuristics.** Receivers, imports and constructors help, but there is no type inference. Same-named functions can be conflated, and dynamic dispatch is invisible.
3. **Embeddings do not feed scoring.** Vectors live in ChromaDB; risk uses signals, complexity and runtime counts only.
4. **Runtime mapping is coarse.** eBPF counts are tied to functions by process name (`comm`) and file-name overlap, not by stack. eBPF needs Linux (or WSL) and root; otherwise AXIOM is static-only.
5. **Patches are templates.** Seven patterns. `verified` means compiles, finding gone, nothing else changed. It does not run your tests.
6. **Replicas.** Graph snapshots, refresh-token revocation and login rate limiting live in the DB, and analyses take a Postgres advisory lock per project, so several replicas are safe on Postgres. On SQLite run one replica. The in-memory graph cache is per process and reloads from the snapshot.
7. **Refresh-token deny list lives in the DB.** Rotated refresh tokens are tracked there, so revocation depends on the DB being shared and reachable.
8. **Embedding privacy.** With `AXIOM_EMBED_PROVIDER=openai`, a source-free descriptor is sent, never raw source. `AXIOM_AIR_GAPPED=true` blocks all non-local providers.
9. **Security model.** Auth may be off only on loopback; a non-loopback bind needs `AXIOM_AUTH_REQUIRED=true`, RS256 keys and `AXIOM_ALLOWED_ROOTS` (unless `AXIOM_ALLOW_INSECURE=true`). Paths are confined to the project root.

---

## Graph neural network (optional)

`axiom/ml/` holds a plain-torch `RiskGNN` (2 GraphSAGE-mean layers and 1 GAT layer with a sigmoid
node head), numpy feature extraction (`features.py`: signals, size, branching, fan-in/out, language,
test flag) and a guarded `predict()` (`infer.py`). Point `AXIOM_GNN_WEIGHTS` at a checkpoint to enable
it; each function then gets `features["gnn_risk"]` beside the rule-based score. `risk_score`, signals,
bands and health are never changed by the model. Without the setting, without torch, with a missing
file or with a feature-schema mismatch, the model does not run and output is byte-identical.
`scripts/train_gnn.py --out models/gnn_v1.pt` trains a checkpoint on the benchmark corpus. It needs
the `ml` extra, splits by repo, and compares against the rule-based score at the 0.7 gate.

## 8. File map

| Layer | Files |
|---|---|
| Entry points | [axiom/main.py](axiom/main.py), [axiom/cli.py](axiom/cli.py) |
| API routers | [axiom/api/](axiom/api/) — `auth`, `projects`, `analysis`, `graph`, `patches`, `health` |
| Core | [axiom/core/](axiom/core/) — `config`, `database`, `security`, `websocket` |
| AI/ML services | [axiom/services/](axiom/services/) — `ast_service`, `embed_service`, `vector_store`, `gnn_service` (graph + scoring), `predict_service`, `patch_service`, `ebpf_service` |
| Workers | [axiom/workers/analysis_worker.py](axiom/workers/analysis_worker.py), [axiom/workers/ebpf_worker.py](axiom/workers/ebpf_worker.py) |
| Kernel probe | [syscall_tracer.bpf.c](axiom/ebpf/syscall_tracer.bpf.c) |
| Models | [axiom/models/](axiom/models/) — `db_models`, `api_models` |
| Dashboard | [dashboard/src/](dashboard/src/) — `Dashboard`, `GraphExplorer`, `ForceGraph` |
| VS Code extension | [vscode-extension/src/](vscode-extension/src/) — `extension`, `axiomClient`, `RiskDecorations`, `RiskViewProvider` |
| CI | [axiom-action/](axiom-action/), [.github/workflows/](.github/workflows/) |
| Deploy | [docker-compose.yml](docker-compose.yml), [Dockerfile](Dockerfile), [k8s/helm/axiom/](k8s/helm/axiom/) |
