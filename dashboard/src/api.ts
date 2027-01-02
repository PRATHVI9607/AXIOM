// api.ts — typed client for the AXIOM REST API: timeouts, typed errors, 401 notification, paged lists.
import { noteLoaded } from "./lib/freshness";
import { getToken } from "./lib/session";

export interface HealthResponse {
  status: string;
  version: string;
  database: boolean;
  ebpf_available: boolean;
  embed_provider: string;
  air_gapped: boolean;
}
export interface ProjectOut {
  id: string;
  name: string;
  root_path: string;
}
export interface JobResponse {
  job_id: string;
  status: string;
  estimated_seconds: number;
}
export interface BreakRow {
  function_id: string;
  function: string;
  file: string;
  line: number;
}
export interface BreakResult {
  target: string;
  breaks: BreakRow[];
  copes: BreakRow[];
  possible: BreakRow[];
  tests_run: number;
  tests_failed: string[];
  rounds: number;
  complete: boolean;
  hung: boolean;
}
export interface BreakJob {
  status: string;
  error: string | null;
  /** While it runs only the progress is known. */
  result: BreakResult | { progress: string } | null;
}
export interface GraphNode {
  id: string;
  label: string;
  risk_score: number;
  language: string;
  file_path: string;
  start_line: number;
  end_line: number;
  /** Matched risk-signal names (graph API `signals`; `features.signals` kept for older backends). */
  signals?: string[];
  /** In a test/fixture file (only listed with includeTests). */
  test?: boolean;
  features?: { signals?: string[] };
}
export interface GraphEdge {
  source: string;
  target: string;
  type: string;
  weight: number;
  /** How the call was resolved; absent from older backends. */
  confidence?: "exact" | "import" | "flow" | "may" | "guess";
}
export interface GraphResponse {
  nodes: GraphNode[];
  edges: GraphEdge[];
  total_nodes: number;
  page: number;
  version?: number;
  truncated?: boolean;
}
export interface BlastEntry {
  function_id: string;
  function_name: string;
  file_path: string;
  risk_score: number;
  failure_path: string[];
  failure_reason: string;
  hops?: number;
  impact?: number;
  path_ids?: string[];
}
export interface FunctionAnalysis {
  function_id: string;
  function_name: string;
  risk_score: number;
  blast_radius: BlastEntry[];
  analysis_time_ms: number;
}
export interface FnRef {
  id: string;
  label: string;
  file_path?: string;
}
export interface FunctionDetail {
  id: string;
  label: string;
  file_path: string;
  start_line: number;
  end_line: number;
  risk_score: number;
  callers: FnRef[];
  callees: FnRef[];
  /** Counts before the server's cap on the two lists above. */
  caller_total: number;
  callee_total: number;
  /** Matched risk names. */
  signals: string[];
  metrics: Record<string, number>;
  /** Per-signal score contribution plus "complexity" and "runtime"; sums to risk_score. */
  risk_breakdown: Record<string, number>;
  /** Sink name -> "tainted" | "constant". */
  taint: Record<string, string>;
}
export interface SimilarFn {
  function_id: string;
  label: string;
  file_path: string;
  start_line: number;
  risk_score: number;
}
export interface SimilarResult {
  /** false: the neighbours only share words with the function */
  semantic: boolean;
  /** closest first */
  results: SimilarFn[];
}
export interface SearchResponse {
  /** false: ranked by shared words only (no embedding model) */
  semantic: boolean;
  /** what to do to get semantic ranking */
  hint?: string | null;
  indexed: number;
  total: number;
  results: { function_id: string; label: string; file_path: string; start_line: number; score: number; risk_score: number }[];
}
export interface RuntimeFunction {
  function_id: string;
  label: string;
  file_path: string;
  syscall_count: number;
  categories: Record<string, number>;
  file_access_count: number;
  net_connect_count: number;
  spawn_count: number;
  priv_esc_count: number;
  top_paths: string[];
}
export interface RuntimeInfo {
  tracer: { enabled: boolean; connected: boolean };
  functions: RuntimeFunction[];
}
export interface FsDirs {
  path: string;
  parent: string | null;
  dirs: { name: string; path: string }[];
  roots: string[];
}
export interface HealthScore {
  current_score: number;
  trend_7d?: number;
  trend_30d?: number;
  history?: { version: number; score: number; created_at: string }[];
  high_risk_count: number;
  medium_risk_count: number;
  low_risk_count: number;
}
export interface PatchOut {
  patch_id: string;
  pattern: string;
  confidence: number;
  verified: boolean;
  line?: number;
  diff?: string;
  description?: string;
  file_path?: string | null;
  original: string;
  patched: string;
  test_results?: Record<string, number | string>;
}

export interface ImpactResult {
  tests: { function_id: string; name: string; file_path: string; node_id: string }[];
  /** true: the list cannot be trusted to be complete, run the whole suite (`reason` says why). */
  run_all: boolean;
  reason: string | null;
  /** The mode actually used; `mode_note` says why it differs or what fast mode can miss. */
  mode: "safe" | "fast";
  mode_note: string | null;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
  get isUnauthorized(): boolean {
    return this.status === 401;
  }
}

/** Map any thrown value to a user-facing message (pure, unit-tested). */
const NOT_ANALYZED = /no graph|no analysis|not been analyzed/i;

export function describeError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 0) return e.message;
    if (e.status === 401) return "Authentication required.";
    if ((e.status === 404 || e.status === 409) && NOT_ANALYZED.test(e.message)) return "No graph yet — run an analysis first.";
    if (e.status === 404) return "Not found — the project or function may no longer exist.";
    if (e.status === 409) return e.message; // a conflict the server explains
    return `Backend error ${e.status}: ${e.message}`;
  }
  return e instanceof Error ? e.message : String(e);
}

/** True when a graph/health fetch failed only because the project has no analysis yet (409, or legacy 404 "No graph"). */
export function isNoGraph(e: unknown): boolean {
  return e instanceof ApiError && (e.status === 409 || (e.status === 404 && /no graph/i.test(e.message)));
}

/** Fires on every 401 so the shell can prompt for a token. */
export const authEvents = new EventTarget();
const TIMEOUT_MS = 10_000;
/** The first insight computation on a big project takes longer than an ordinary request. */
const SLOW_MS = 120_000;

async function errorFromResponse(res: Response): Promise<ApiError> {
  let detail = res.statusText;
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    /* non-JSON error body */
  }
  return new ApiError(detail || `HTTP ${res.status}`, res.status);
}

async function send<T>(path: string, init: RequestInit, timeout: number): Promise<{ body: T; total: string | null }> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeout);
  const token = getToken();
  try {
    const url = /^\/(health|ready)/.test(path) ? path : `/api/v1${path}`;
    const res = await fetch(url, {
      ...init,
      signal: ctrl.signal,
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...init.headers,
      },
    });
    // which analysis this reply shows, for the live socket to compare with; 409 = none yet
    const pid = /^\/(?:graph|insights|search)\/([^/?]+)/.exec(path)?.[1];
    const version = res.status === 409 ? "0" : res.headers.get("X-Graph-Version");
    if (pid && version !== null) noteLoaded(decodeURIComponent(pid), Number(version));
    if (!res.ok) {
      const err = await errorFromResponse(res);
      if (err.isUnauthorized) authEvents.dispatchEvent(new Event("unauthorized"));
      throw err;
    }
    return { body: (await res.json()) as T, total: res.headers.get("X-Total-Count") };
  } catch (e) {
    if (e instanceof ApiError) throw e;
    if (e instanceof DOMException && e.name === "AbortError") throw new ApiError(`Request timed out after ${timeout / 1000} s.`, 0);
    throw new ApiError("Cannot reach the AXIOM backend.", 0);
  } finally {
    clearTimeout(timer);
  }
}

export async function request<T>(path: string, init: RequestInit = {}, timeout = TIMEOUT_MS): Promise<T> {
  return (await send<T>(path, init, timeout)).body;
}

export interface Page<T> {
  items: T[];
  total: number;
}

/** A bare-list endpoint: the body is one page, the header says how many match. */
async function listPage<T>(path: string, normalize: (raw: unknown) => T[]): Promise<Page<T>> {
  const { body, total } = await send<unknown>(path, {}, SLOW_MS);
  const items = normalize(body);
  return { items, total: total === null ? items.length : Number(total) };
}

export interface ListParams {
  limit: number;
  offset?: number;
  q?: string;
  sort?: string;
  order?: "asc" | "desc";
}

/** Query string from the set values only; arrays repeat the key. */
export function queryString(params: Record<string, string | number | boolean | readonly string[] | undefined>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) v.forEach((x: string) => p.append(k, x));
    else if (v !== undefined && v !== "" && v !== false && v !== 0) p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

const enc = encodeURIComponent;

function asRefs(v: unknown): FnRef[] {
  if (!Array.isArray(v)) return [];
  return v.map((r): FnRef => {
    if (typeof r === "string") return { id: r, label: r };
    const o = r as Partial<FnRef> & { function_id?: string; function_name?: string; name?: string };
    const id = o.id ?? o.function_id ?? "";
    return { id, label: o.label ?? o.function_name ?? o.name ?? id, file_path: o.file_path };
  });
}

function splitSignals(
  signals: unknown,
  metrics: unknown,
  names: unknown,
): Pick<FunctionDetail, "signals" | "metrics"> {
  const out: Record<string, number> = {};
  const add = (o: unknown) => {
    if (typeof o === "object" && o !== null && !Array.isArray(o))
      for (const [k, v] of Object.entries(o)) if (typeof v === "number") out[k] = v;
  };
  add(metrics);
  add(signals); // older backends sent signals as a name -> number map
  // Backend sends matched risk names in `signal_names`; `signals` may be a list or a metric map.
  const list = Array.isArray(names) ? names : Array.isArray(signals) ? signals : [];
  return { signals: list.map(String), metrics: out };
}

/** Keeps only entries whose value passes `ok`; anything else (missing, wrong shape) becomes {}. */
function pickMap<T>(raw: unknown, ok: (v: unknown) => v is T): Record<string, T> {
  const out: Record<string, T> = {};
  if (typeof raw === "object" && raw !== null && !Array.isArray(raw)) for (const [k, v] of Object.entries(raw)) if (ok(v)) out[k] = v;
  return out;
}

/** Tolerant normalizer: the detail endpoint's exact shape may evolve additively. */
export function normalizeDetail(raw: Record<string, unknown>): FunctionDetail {
  const r = raw as Partial<FunctionDetail> & {
    function_id?: string;
    function_name?: string;
    name?: string;
    signal_names?: unknown;
  };
  return {
    id: r.id ?? r.function_id ?? "",
    label: r.label ?? r.function_name ?? r.name ?? "",
    file_path: r.file_path ?? "",
    start_line: r.start_line ?? 0,
    end_line: r.end_line ?? 0,
    risk_score: r.risk_score ?? 0,
    callers: asRefs(r.callers),
    callees: asRefs(r.callees),
    caller_total: typeof r.caller_total === "number" ? r.caller_total : asRefs(r.callers).length,
    callee_total: typeof r.callee_total === "number" ? r.callee_total : asRefs(r.callees).length,
    ...splitSignals(r.signals, r.metrics, r.signal_names),
    risk_breakdown: pickMap(r.risk_breakdown, (v): v is number => typeof v === "number"),
    taint: pickMap(r.taint, (v): v is string => typeof v === "string"),
  };
}

export function normalizeSimilar(raw: unknown): SimilarResult {
  const r = (raw ?? {}) as Rec;
  const rows: unknown[] = Array.isArray(r.results) ? r.results : [];
  const results = rows
    .filter((x): x is Record<string, unknown> => typeof x === "object" && x !== null && typeof (x as Rec).function_id === "string")
    .map((x) => ({
      function_id: String(x.function_id),
      label: typeof x.label === "string" ? x.label : String(x.function_id),
      file_path: typeof x.file_path === "string" ? x.file_path : "",
      start_line: typeof x.start_line === "number" ? x.start_line : 0,
      risk_score: typeof x.risk_score === "number" ? x.risk_score : 0,
    }));
  return { semantic: r.semantic === true, results };
}

// ---- Insights (normalised tolerantly: the backend shapes may grow additively) ----
export type Confidence = "high" | "medium" | "low";
export interface InsightsSummary {
  dead: Record<Confidence, number>;
  unusedImports: number;
  deadFiles: number;
  cycles: number;
  largestCycle: number;
  cloneGroups: number;
  duplicatedLines: number;
  topHotspot: string;
  modules: number;
  mostUnstable: string;
}
export interface DeadFn {
  id: string;
  name: string;
  file_path: string;
  line: number;
  confidence: Confidence;
  reason: string;
}
export interface UnusedImport {
  file_path: string;
  line: number;
  name: string;
  confidence: Confidence;
}
export interface DeadFile {
  file_path: string;
  functions: number;
  reason: string;
}
export interface DeadCode {
  functions: DeadFn[];
  unusedImports: UnusedImport[];
  deadFiles: DeadFile[];
}
export interface CycleSuggestion {
  source: string;
  target: string;
  hint?: string;
}
export interface Cycle {
  nodes: string[];
  size: number;
  edges: number;
  path: string[];
  suggestions: CycleSuggestion[];
  /** false: the cycle was too large to minimise, so some suggested cuts may be unnecessary. */
  minimal: boolean;
}
export interface Hotspot {
  id: string;
  name: string;
  file_path: string;
  pagerank: number;
  betweenness: number;
  fan_in: number;
  fan_out: number;
  risk_score: number;
  score: number;
  /** Weighted shares of the score, normalised over the whole project. */
  parts: { pagerank: number; betweenness: number; risk: number };
}
export interface ModuleNode {
  file: string;
  functions: number;
  fan_in: number;
  fan_out: number;
  instability: number;
  avg_risk: number;
}
export interface ModuleEdge {
  source: string;
  target: string;
  weight: number;
}
export interface CloneMember {
  id: string;
  name: string;
  file_path: string;
  start_line: number;
  end_line: number;
  source?: string;
}
export interface CloneGroup {
  id: string;
  kind: string;
  similarity: number;
  tokens: number;
  members: CloneMember[];
  /** Members in the group, including ones the server did not send. */
  memberCount: number;
}

type Rec = Record<string, unknown>;
const rec = (v: unknown): Rec => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Rec) : {});
const list = (v: unknown): Rec[] => (Array.isArray(v) ? v.map(rec) : []);
const str = (v: unknown, d = ""): string => (typeof v === "string" ? v : v == null ? d : String(v));
const num = (v: unknown, d = 0): number => (typeof v === "number" && Number.isFinite(v) ? v : d);
/** A count that may arrive as a number, a list, or a `{count|total}` object. */
const count = (v: unknown): number => (Array.isArray(v) ? v.length : typeof v === "object" && v !== null ? num(rec(v).count ?? rec(v).total) : num(v));
const conf = (v: unknown): Confidence => (v === "high" || v === "medium" ? v : "low");
const first = (...v: unknown[]) => v.find((x) => x !== undefined && x !== null);

export function normalizeSummary(raw: Rec): InsightsSummary {
  const dead = rec(raw.dead);
  const largest = rec(raw.largest_cycle);
  const clones = rec(raw.clones);
  const hot = rec(raw.top_hotspot ?? raw.hotspot);
  const mods = rec(raw.modules);
  const unstable = rec(first(mods.most_unstable, raw.most_unstable));
  return {
    dead: { high: num(dead.high), medium: num(dead.medium), low: num(dead.low) },
    unusedImports: count(raw.unused_imports),
    deadFiles: count(raw.dead_files),
    cycles: count(raw.cycles),
    largestCycle: typeof raw.largest_cycle === "number" ? raw.largest_cycle : num(largest.size),
    cloneGroups: num(clones.groups, count(raw.clones)),
    duplicatedLines: num(clones.duplicated_lines),
    topHotspot: str(first(hot.name, raw.top_hotspot), "none"),
    modules: typeof raw.modules === "number" ? raw.modules : num(mods.count),
    mostUnstable: str(first(unstable.file, mods.most_unstable, raw.most_unstable), "none"),
  };
}

export function normalizeDeadCode(raw: Rec): DeadCode {
  return {
    functions: list(raw.functions).map((f) => ({
      id: str(f.function_id ?? f.id),
      name: str(f.qualified_name ?? f.name),
      file_path: str(f.file_path),
      line: num(f.line ?? f.start_line),
      confidence: conf(f.confidence),
      reason: str(f.reason),
    })),
    unusedImports: list(raw.unused_imports).map((i) => ({ file_path: str(i.file_path), line: num(i.line), name: str(i.name), confidence: conf(i.confidence) })),
    deadFiles: list(raw.dead_files).map((d) => ({ file_path: str(d.file_path), functions: num(d.functions), reason: str(d.reason) })),
  };
}

function normalizeCycle(c: Rec): Cycle {
  const nodes = Array.isArray(c.nodes) ? c.nodes.map(String) : [];
  const raw = Array.isArray(c.example_path) ? c.example_path.map(String) : Array.isArray(c.path) ? c.path.map(String) : nodes;
  // The backend closes the loop (a, b, a); the page draws the wrap-around edge itself.
  const path = raw.length > 2 && raw[0] === raw[raw.length - 1] ? raw.slice(0, -1) : raw;
  const sugg = list(first(c.suggestions, c.break_suggestions, c.break_edges)).map((s) => ({
    source: str(first(s.source, s.from)),
    target: str(first(s.target, s.to)),
    hint: str(first(s.hint, s.reason, s.suggestion)) || undefined,
  }));
  return { nodes, size: num(c.size, nodes.length), edges: num(c.edges), path, suggestions: sugg, minimal: c.minimal !== false };
}

export function normalizeCycles(raw: unknown): Cycle[] {
  const items = Array.isArray(raw) ? raw : rec(raw).cycles;
  return list(items).map(normalizeCycle);
}

export function normalizeHotspots(raw: unknown): Hotspot[] {
  const items = Array.isArray(raw) ? raw : rec(raw).hotspots;
  return list(items).map((h) => ({
    id: str(h.function_id ?? h.id),
    name: str(h.name),
    file_path: str(h.file_path),
    pagerank: num(h.pagerank),
    betweenness: num(h.betweenness),
    fan_in: num(h.fan_in),
    fan_out: num(h.fan_out),
    risk_score: num(h.risk_score),
    score: num(h.score),
    parts: { pagerank: num(rec(h.parts).pagerank), betweenness: num(rec(h.parts).betweenness), risk: num(rec(h.parts).risk) },
  }));
}

export function normalizeModules(raw: Rec): { nodes: ModuleNode[]; edges: ModuleEdge[] } {
  return {
    nodes: list(raw.nodes).map((n) => ({
      file: str(n.file),
      functions: num(n.functions),
      fan_in: num(n.fan_in),
      fan_out: num(n.fan_out),
      instability: num(n.instability),
      avg_risk: num(n.avg_risk),
    })),
    edges: list(raw.edges).map((e) => ({ source: str(e.source), target: str(e.target), weight: num(e.weight, 1) })),
  };
}

export function normalizeClones(raw: unknown): CloneGroup[] {
  const items = Array.isArray(raw) ? raw : rec(raw).clones ?? rec(raw).groups;
  return list(items).map((g, i) => ({
    id: str(g.group_id ?? g.id, String(i)),
    kind: str(g.kind, "exact"),
    similarity: num(g.similarity, 1),
    tokens: num(g.tokens),
    memberCount: num(g.member_count, list(g.members).length),
    members: list(g.members).map((m) => ({
      id: str(m.function_id ?? m.id),
      name: str(m.name),
      file_path: str(m.file_path),
      start_line: num(m.start_line),
      end_line: num(m.end_line),
      source: typeof m.source === "string" ? m.source : typeof m.source_text === "string" ? m.source_text : undefined,
    })),
  }));
}

export interface GraphFilters {
  q?: string;
  minRisk?: number;
  /** Also list test/fixture functions (hidden by default, like `axiom check`). */
  includeTests?: boolean;
}

export interface FileFinding {
  file_path: string;
  risk_score: number;
  functions: number;
  signals: string[];
  top_id: string;
  top_name: string;
  top_signals: string[];
}

export interface Overview {
  health: HealthScore;
  top: (GraphNode & { loc: number | null; branches: number | null })[];
  total: number;
  /** Null while the server is still computing insights. */
  insights: InsightsSummary | null;
}

export type DeadSection = "functions" | "unused_imports" | "dead_files";
export type DeadPage = DeadCode & { total: Record<DeadSection, number> };

export type Modules = ReturnType<typeof normalizeModules> & { total: number };

const ins = (pid: string, tail = "") => `/insights/${enc(pid)}${tail}`;
const listQuery = ({ limit, offset, q, sort, order }: ListParams) => ({ limit, offset, q, sort, order });

export const api = {
  health: () => request<HealthResponse>("/health"),
  login: (email: string, password: string) =>
    request<{ access_token: string }>("/auth/local", { method: "POST", body: JSON.stringify({ email, password }) }),
  /** Tests reaching one function, plus whatever changed since `base` when given (fast mode needs it). */
  impact: (pid: string, fid: string, mode: ImpactResult["mode"], base: string) =>
    request<ImpactResult>(
      `/insights/${enc(pid)}/impact`,
      { method: "POST", body: JSON.stringify({ changed_function_ids: [fid], mode, ...(base ? { base, coverage: true } : {}) }) },
      SLOW_MS,
    ),
  projects: () => request<ProjectOut[]>("/projects"),
  createProject: (name: string, rootPath: string) =>
    request<ProjectOut>("/projects", { method: "POST", body: JSON.stringify({ name, root_path: rootPath, languages: [] }) }),
  fsDirs: (path?: string) => request<FsDirs>(`/fs/dirs${path ? `?path=${enc(path)}` : ""}`),
  analyzeWorkspace: (pid: string) => request<JobResponse>(`/analyze/workspace?project_id=${enc(pid)}`, { method: "POST" }),
  functions: (pid: string, params: ListParams & GraphFilters) =>
    request<Page<GraphNode>>(
      `/graph/${enc(pid)}/functions${queryString({ ...listQuery(params), min_risk: params.minRisk, include_tests: params.includeTests })}`,
      {},
      SLOW_MS,
    ),
  files: (pid: string, params: ListParams & { flagged?: boolean }) =>
    request<Page<FileFinding>>(`/graph/${enc(pid)}/files${queryString({ ...listQuery(params), flagged: params.flagged })}`, {}, SLOW_MS),
  subgraph: (pid: string, { q, minRisk, includeTests, focus, include }: GraphFilters & { focus: readonly string[]; include: readonly string[] }) =>
    request<GraphResponse>(`/graph/${enc(pid)}/subgraph${queryString({ q, min_risk: minRisk, include_tests: includeTests, focus, include })}`, {}, SLOW_MS),
  overview: async (pid: string): Promise<Overview> => {
    const raw = await request<Omit<Overview, "insights"> & { insights: Rec | null }>(`/graph/${enc(pid)}/overview`, {}, SLOW_MS);
    return { ...raw, insights: raw.insights ? normalizeSummary(raw.insights) : null };
  },
  // a cold embedding model can take a minute or two to load before it answers
  search: (pid: string, q: string) => request<SearchResponse>(`/search/${enc(pid)}?${new URLSearchParams({ q, k: "10" })}`, {}, SLOW_MS),
  functionDetail: async (pid: string, fid: string) =>
    normalizeDetail(await request<Record<string, unknown>>(`/graph/${enc(pid)}/function/${enc(fid)}?refs_limit=200`, {}, SLOW_MS)),
  similarFunctions: async (pid: string, fid: string) =>
    normalizeSimilar(await request<unknown>(`/graph/${enc(pid)}/function/${enc(fid)}/similar?k=5`)),
  runtime: (pid: string, fid?: string) =>
    request<RuntimeInfo>(`/graph/${enc(pid)}/runtime${fid ? `?function_id=${enc(fid)}` : ""}`),
  analyzeFunction: (pid: string, fid: string) =>
    request<FunctionAnalysis>("/analyze/function", { method: "POST", body: JSON.stringify({ project_id: pid, function_id: fid }) }, SLOW_MS),
  breakFunction: (pid: string, fid: string) =>
    request<JobResponse>("/analyze/break", { method: "POST", body: JSON.stringify({ project_id: pid, function_id: fid }) }, SLOW_MS),
  breakJob: (jobId: string) => request<BreakJob>(`/analyze/jobs/${enc(jobId)}`),
  insightsSummary: async (pid: string) => normalizeSummary(await request<Rec>(ins(pid), {}, SLOW_MS)),
  deadCode: async (pid: string, params: ListParams & { section: DeadSection; minConfidence: Confidence }): Promise<DeadPage> => {
    const raw = await request<Rec>(
      ins(pid, `/deadcode${queryString({ ...listQuery(params), section: params.section, min_confidence: params.minConfidence })}`),
      {},
      SLOW_MS,
    );
    const total = rec(raw.total);
    return {
      ...normalizeDeadCode(raw),
      total: { functions: num(total.functions), unused_imports: num(total.unused_imports), dead_files: num(total.dead_files) },
    };
  },
  cycles: (pid: string, params: ListParams) => listPage(ins(pid, `/cycles${queryString({ level: "file", ...listQuery(params) })}`), normalizeCycles),
  hotspots: (pid: string, params: ListParams) => listPage(ins(pid, `/hotspots${queryString({ top: 500, ...listQuery(params) })}`), normalizeHotspots),
  clones: (pid: string, params: ListParams) => listPage(ins(pid, `/clones${queryString({ member_limit: 10, ...listQuery(params) })}`), normalizeClones),
  modules: async (pid: string, params: ListParams): Promise<Modules> => {
    const raw = await request<Rec>(ins(pid, `/modules${queryString(listQuery(params))}`), {}, SLOW_MS);
    const m = normalizeModules(raw);
    return { ...m, total: num(raw.total, m.nodes.length) };
  },
  generatePatches: (pid: string, filePath: string) =>
    request<PatchOut[]>(`/patches/${enc(pid)}/generate`, { method: "POST", body: JSON.stringify({ file_path: filePath }) }, SLOW_MS),
};
