// axiomClient.ts — typed HTTP client for the AXIOM backend: timeouts, encoded paths, typed errors, token refresh.
import * as vscode from "vscode";
import type { Patch } from "./patches";
import { AxiomError, type DeadFunction, type ImpactResult, type SaveReport } from "./util";

export interface HealthResponse {
  status: string;
  version: string;
  ebpf_available: boolean;
}
export interface GraphNode {
  id: string;
  label: string;
  risk_score: number;
  language: string;
  file_path: string;
  start_line: number;
  end_line: number;
  /** Blast radius of the last save's report; absent from a plain graph fetch. */
  affected?: number;
  callers?: string[];
}
export interface GraphResponse {
  nodes: GraphNode[];
  total_nodes: number;
  page: number;
  version?: number;
  truncated?: boolean;
}
export interface HealthScore {
  current_score: number;
  trend_7d?: number;
  high_risk_count: number;
  medium_risk_count: number;
  low_risk_count: number;
}
export interface BlastEntry {
  function_id: string;
  function_name: string;
  file_path: string;
  risk_score: number;
  failure_path: string[];
  failure_reason: string;
}
export interface FunctionAnalysis {
  function_id: string;
  function_name: string;
  risk_score: number;
  blast_radius: BlastEntry[];
}
interface TokenPair {
  access_token: string;
  refresh_token: string;
}

const T_ANALYZE = 10_000;
const T_DEFAULT = 5_000;
const T_SAVE = 60_000; // the first save after a server restart rebuilds its caches
const T_PATCH = 30_000;
const T_SEARCH = 120_000; // a cold embedding model takes a while to load
const enc = encodeURIComponent;

export interface SearchResponse {
  semantic: boolean;
  hint?: string | null;
  results: { label: string; file_path: string; start_line: number }[];
}

export class AxiomClient {
  private refreshing?: Promise<string | undefined>;

  constructor(private readonly context: vscode.ExtensionContext) {}

  get baseUrl(): string {
    return vscode.workspace.getConfiguration("axiom").get<string>("serverUrl", "http://localhost:8000").replace(/\/$/, "");
  }

  async getToken(): Promise<string | undefined> {
    return this.context.secrets.get("axiom.token");
  }

  /**
   * Store a pasted token: a raw access token or API key, or the JSON body of /auth/local (access + refresh).
   * It replaces the whole login: a refresh token left from before would silently act as the earlier user.
   */
  async saveToken(input: string): Promise<void> {
    let pair: Partial<TokenPair> = {};
    try {
      pair = (JSON.parse(input) as Partial<TokenPair> | null) ?? {};
    } catch {
      /* not JSON: a raw token */
    }
    if (pair.access_token && pair.refresh_token) await this.context.secrets.store("axiom.refresh", pair.refresh_token);
    else await this.context.secrets.delete("axiom.refresh");
    await this.context.secrets.store("axiom.token", pair.access_token ?? input.trim());
  }

  private async fetchJson<T>(path: string, init: RequestInit, timeoutMs: number, token: string | undefined): Promise<T> {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const res = await fetch(`${this.baseUrl}${path}`, {
        ...init,
        signal: ctrl.signal,
        headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      });
      if (!res.ok) {
        let detail = res.statusText;
        try {
          const body = (await res.json()) as { detail?: unknown };
          if (typeof body.detail === "string") detail = body.detail;
        } catch {
          /* non-JSON error body */
        }
        throw new AxiomError(detail, res.status);
      }
      return (await res.json()) as T;
    } catch (e) {
      if (e instanceof AxiomError) throw e;
      if (e instanceof DOMException && e.name === "AbortError") throw new AxiomError(`AXIOM request timed out after ${timeoutMs / 1000} s.`, 0);
      throw new AxiomError(`Cannot reach the AXIOM backend at ${this.baseUrl}.`, 0);
    } finally {
      clearTimeout(timer);
    }
  }

  /** The access token to use after the server refused `used`; undefined when the login is over. */
  async renew(used: string | undefined): Promise<string | undefined> {
    const current = await this.getToken();
    if (current !== used) return current; // renewed or replaced while the request was on its way
    // A refresh token works once, so requests refused together share one refresh.
    this.refreshing ??= this.refresh().finally(() => (this.refreshing = undefined));
    return this.refreshing;
  }

  private async refresh(): Promise<string | undefined> {
    const refresh = await this.context.secrets.get("axiom.refresh");
    if (!refresh) return undefined;
    let pair: TokenPair | undefined;
    let refused = false;
    try {
      pair = await this.fetchJson<TokenPair>("/api/v1/auth/refresh", { method: "POST", body: JSON.stringify({ refresh_token: refresh }) }, T_DEFAULT, undefined);
    } catch (e) {
      refused = e instanceof AxiomError && e.status === 401;
    }
    // Another window renewed it, or the user pasted a new login meanwhile: that one counts.
    if ((await this.context.secrets.get("axiom.refresh")) !== refresh) return this.getToken();
    if (refused) await this.context.secrets.delete("axiom.refresh");
    if (!pair) return undefined;
    await this.context.secrets.store("axiom.token", pair.access_token);
    await this.context.secrets.store("axiom.refresh", pair.refresh_token);
    return pair.access_token;
  }

  private async request<T>(path: string, init: RequestInit = {}, timeoutMs = T_DEFAULT): Promise<T> {
    const token = await this.getToken();
    try {
      return await this.fetchJson<T>(path, init, timeoutMs, token);
    } catch (e) {
      if (!(e instanceof AxiomError && e.status === 401)) throw e;
      const fresh = await this.renew(token);
      if (!fresh) throw e;
      return this.fetchJson<T>(path, init, timeoutMs, fresh);
    }
  }

  health(): Promise<HealthResponse> {
    return this.fetchJson<HealthResponse>("/health", {}, T_DEFAULT, undefined);
  }

  async analyzeFile(projectId: string, filePath: string): Promise<void> {
    await this.request("/api/v1/analyze/file", { method: "POST", body: JSON.stringify({ project_id: projectId, file_path: filePath, force_reembed: false }) }, T_ANALYZE);
  }

  /** Re-analyze a saved file; the reply echoes `version`. */
  analyzeSave(projectId: string, filePath: string, version: number): Promise<SaveReport> {
    return this.request("/api/v1/analyze/save", { method: "POST", body: JSON.stringify({ project_id: projectId, file_path: filePath, version }) }, T_SAVE);
  }

  /** Start a full scan; resolves to the job id to poll with `getJob`. */
  async analyzeWorkspace(projectId: string): Promise<string> {
    return (await this.request<{ job_id: string }>(`/api/v1/analyze/workspace?project_id=${enc(projectId)}`, { method: "POST" }, T_ANALYZE)).job_id;
  }

  /** Make a function fail in a copy of the project; resolves to the job id to poll with `getJob`. */
  async breakFunction(projectId: string, functionId: string): Promise<string> {
    return (await this.request<{ job_id: string }>("/api/v1/analyze/break", { method: "POST", body: JSON.stringify({ project_id: projectId, function_id: functionId }) }, T_ANALYZE)).job_id;
  }

  getJob(jobId: string): Promise<{ status: string; error?: string | null; result?: unknown }> {
    return this.request(`/api/v1/analyze/jobs/${enc(jobId)}`);
  }

  analyzeFunction(projectId: string, functionId: string): Promise<FunctionAnalysis> {
    return this.request("/api/v1/analyze/function", { method: "POST", body: JSON.stringify({ project_id: projectId, function_id: functionId }) }, T_ANALYZE);
  }

  /** All nodes of the project, paging at the server maximum (2000). */
  async getGraph(projectId: string): Promise<GraphResponse> {
    const nodes: GraphNode[] = [];
    let first: GraphResponse | undefined;
    for (let page = 1; page <= 25; page++) {
      const r = await this.request<GraphResponse>(`/api/v1/graph/${enc(projectId)}?page=${page}&page_size=2000`);
      first ??= r;
      nodes.push(...r.nodes);
      if (r.nodes.length === 0 || nodes.length >= r.total_nodes) break;
    }
    return { ...(first as GraphResponse), nodes };
  }

  getHealthScore(projectId: string): Promise<HealthScore> {
    return this.request(`/api/v1/graph/${enc(projectId)}/health`);
  }

  searchCode(projectId: string, query: string): Promise<SearchResponse> {
    return this.request(`/api/v1/search/${enc(projectId)}?q=${enc(query)}&k=20`, {}, T_SEARCH);
  }

  /** Dead-code candidates; tolerates `name`/`function_name` and a bare-array body. */
  async getDeadFunctions(projectId: string): Promise<DeadFunction[]> {
    const r = await this.request<{ functions?: DeadFunction[] } | DeadFunction[]>(`/api/v1/insights/${enc(projectId)}/deadcode?min_confidence=medium`);
    return Array.isArray(r) ? r : (r.functions ?? []);
  }

  /** `base` is the git ref `changedFiles` are compared with; without it the server says run all. */
  getImpact(projectId: string, changedFiles: string[], base?: string, mode: "safe" | "fast" = "safe"): Promise<ImpactResult> {
    return this.request(`/api/v1/insights/${enc(projectId)}/impact`, { method: "POST", body: JSON.stringify({ changed_files: changedFiles, base, coverage: base !== undefined, mode }) }, T_ANALYZE);
  }

  /** Detect and patch risks in one file; long timeout because opt-in LLM patches are slow. */
  generatePatches(projectId: string, filePath: string): Promise<Patch[]> {
    return this.request(`/api/v1/patches/${enc(projectId)}/generate`, { method: "POST", body: JSON.stringify({ file_path: filePath }) }, T_PATCH);
  }

  async setPatchStatus(projectId: string, patchId: string, action: "accept" | "reject"): Promise<void> {
    await this.request(`/api/v1/patches/${enc(projectId)}/${enc(patchId)}/${action}`, { method: "POST" });
  }

  async createProject(name: string, rootPath: string): Promise<string> {
    const r = await this.request<{ id: string }>("/api/v1/projects", { method: "POST", body: JSON.stringify({ name, root_path: rootPath.replace(/\\/g, "/"), languages: [] }) });
    return r.id;
  }
}
