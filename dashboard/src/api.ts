// api.ts — typed client for the AXIOM REST API: 10 s timeouts, typed errors, 401 notification.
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
export interface GraphNode {
  id: string;
  label: string;
  risk_score: number;
  language: string;
  file_path: string;
  start_line: number;
  end_line: number;
}
export interface GraphEdge {
  source: string;
  target: string;
  type: string;
  weight: number;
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
  /** Matched risk names. */
  signals: string[];
  metrics: Record<string, number>;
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
export function describeError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 0) return e.message;
    if (e.status === 401) return "Authentication required.";
    if (e.status === 404) return "Not found — the project or function may no longer exist.";
    if (e.status === 409) return "No graph yet — run an analysis first.";
    return `Backend error ${e.status}: ${e.message}`;
  }
  return e instanceof Error ? e.message : String(e);
}

/** Fires on every 401 so the shell can prompt for a token. */
export const authEvents = new EventTarget();
const TIMEOUT_MS = 10_000;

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

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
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
    if (!res.ok) {
      const err = await errorFromResponse(res);
      if (err.isUnauthorized) authEvents.dispatchEvent(new Event("unauthorized"));
      throw err;
    }
    return (await res.json()) as T;
  } catch (e) {
    if (e instanceof ApiError) throw e;
    if (e instanceof DOMException && e.name === "AbortError") throw new ApiError("Request timed out after 10 s.", 0);
    throw new ApiError("Cannot reach the AXIOM backend.", 0);
  } finally {
    clearTimeout(timer);
  }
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
    ...splitSignals(r.signals, r.metrics, r.signal_names),
  };
}

export interface GraphQuery {
  q?: string;
  minRisk?: number;
}

export const api = {
  health: () => request<HealthResponse>("/health"),
  projects: () => request<ProjectOut[]>("/projects"),
  graph: (pid: string, { q, minRisk }: GraphQuery = {}) => {
    const p = new URLSearchParams({ page: "1", page_size: "2000" });
    if (q) p.set("q", q);
    if (minRisk) p.set("min_risk", String(minRisk));
    return request<GraphResponse>(`/graph/${enc(pid)}?${p}`);
  },
  healthScore: (pid: string) => request<HealthScore>(`/graph/${enc(pid)}/health`),
  functionDetail: async (pid: string, fid: string) =>
    normalizeDetail(await request<Record<string, unknown>>(`/graph/${enc(pid)}/function/${enc(fid)}`)),
  analyzeFunction: (pid: string, fid: string) =>
    request<FunctionAnalysis>("/analyze/function", {
      method: "POST",
      body: JSON.stringify({ project_id: pid, function_id: fid }),
    }),
  generatePatches: (pid: string, filePath: string) =>
    request<PatchOut[]>(`/patches/${enc(pid)}/generate`, {
      method: "POST",
      body: JSON.stringify({ file_path: filePath }),
    }),
};
