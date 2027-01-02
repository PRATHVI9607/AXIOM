// util.ts — pure helpers (no vscode import so they are unit-testable): path matching, debounce, error mapping, risk bands.
export type RiskBand = "low" | "med" | "high";

export function riskBand(score: number): RiskBand {
  return score >= 0.7 ? "high" : score >= 0.4 ? "med" : "low"; // same bands as the backend and dashboard
}

/** Status-bar text, e.g. "AXIOM 0.91 ▲0.04 (7d)"; the delta is omitted when ~zero. */
export function formatStatus(score: number, d7?: number): string {
  const delta = d7 && Math.abs(d7) >= 0.005 ? ` ${d7 > 0 ? "▲" : "▼"}${Math.abs(d7).toFixed(2)} (7d)` : "";
  return `AXIOM ${score.toFixed(2)}${delta}`;
}

export function normalizePath(p: string): string {
  return p.replace(/\\/g, "/").replace(/\/+/g, "/").replace(/\/$/, "");
}

/** Make `file` relative to `root` (both normalized); returns the normalized file unchanged if outside root. */
export function toRelative(file: string, root: string | undefined): string {
  const f = normalizePath(file);
  if (!root) return f;
  const r = normalizePath(root);
  return f.startsWith(`${r}/`) ? f.slice(r.length + 1) : f;
}

/**
 * Pick the key matching `docPath` on a path-separator boundary, preferring the longest match.
 * `domain.py` never matches `main.py`; `a/main.py` beats `main.py` for `/repo/a/main.py`.
 */
export function bestMatch(docPath: string, keys: Iterable<string>, root?: string): string | undefined {
  const doc = normalizePath(docPath);
  const rel = toRelative(doc, root);
  let best: string | undefined;
  for (const raw of keys) {
    const key = normalizePath(raw);
    const hit =
      key === doc ||
      key === rel ||
      doc.endsWith(`/${key}`) ||
      (key.endsWith(`/${doc}`) && doc.includes("/")) ||
      (!!root && toRelative(key, root) === rel);
    if (hit && (best === undefined || key.length > normalizePath(best).length)) best = raw;
  }
  return best;
}

/** Per-key trailing debounce: only the last call for a key within `ms` runs. */
export function debounceByKey<A extends unknown[]>(fn: (key: string, ...a: A) => void, ms: number) {
  const timers = new Map<string, ReturnType<typeof setTimeout>>();
  return {
    call(key: string, ...a: A): void {
      const prev = timers.get(key);
      if (prev) clearTimeout(prev);
      timers.set(
        key,
        setTimeout(() => {
          timers.delete(key);
          fn(key, ...a);
        }, ms),
      );
    },
    dispose(): void {
      timers.forEach(clearTimeout);
      timers.clear();
    },
  };
}

export class AxiomError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "AxiomError";
  }
}

/** User-facing message from any thrown value; relies on typed status, never on substring matching. */
export function describeError(e: unknown): string {
  if (e instanceof AxiomError) {
    if (e.status === 0) return e.message;
    if (e.status === 401) return "AXIOM needs an API token (run 'AXIOM: Set API Token').";
    if (e.status === 404) return "AXIOM: not found (stale project id or unknown function).";
    if (e.status === 409 && /no graph|no analysis|not been analyzed/i.test(e.message)) return "AXIOM: no graph yet. Run 'AXIOM: Analyze Workspace' first.";
    if (e.status === 409) return `AXIOM: ${e.message}`; // a conflict the server explains
    return `AXIOM backend error ${e.status}: ${e.message}`;
  }
  return e instanceof Error ? e.message : String(e);
}

/** Exponential reconnect delay with a cap. */
export function backoffDelay(attempt: number, baseMs = 500, maxMs = 15_000): number {
  return Math.min(maxMs, baseMs * 2 ** Math.max(0, attempt));
}

/** Convert an http(s) base URL to the project WebSocket URL. */
export function wsUrl(baseUrl: string, projectId: string): string {
  return `${baseUrl.replace(/\/$/, "").replace(/^http/, "ws")}/ws/${encodeURIComponent(projectId)}`;
}

export const SOURCE_EXTS = ["py", "js", "jsx", "ts", "tsx", "go", "c", "cpp", "cc", "cxx", "h", "hpp", "java", "rs", "mjs", "cjs", "mts", "cts"];
export const SOURCE_GLOB = `**/*.{${SOURCE_EXTS.join(",")}}`;
const isSource = (p: string): boolean => SOURCE_EXTS.includes(p.split(".").pop() ?? "") && p.includes(".");

/** True when `file` lies under `root` (normalized, separator-bounded). */
export function isInside(file: string, root: string): boolean {
  return normalizePath(file).startsWith(`${normalizePath(root)}/`);
}

/** `.venv` launchers found in each workspace folder and up to 3 parents; `axiom` wins over `python` per venv. */
export function findVenvLaunchers(folders: string[], exists: (p: string) => boolean, win: boolean): { cmd: string; kind: "axiom" | "python"; dir: string }[] {
  const out: { cmd: string; kind: "axiom" | "python"; dir: string }[] = [];
  const sep = win ? "\\" : "/";
  const bin = win ? "Scripts" : "bin";
  const exe = (n: string) => (win ? `${n}.exe` : n);
  for (const folder of folders) {
    let dir = folder;
    for (let up = 0; up < 4; up++) {
      const venv = `${dir}${sep}.venv${sep}${bin}${sep}`;
      if (exists(venv + exe("axiom"))) out.push({ cmd: venv + exe("axiom"), kind: "axiom", dir });
      else if (exists(venv + exe("python"))) out.push({ cmd: venv + exe("python"), kind: "python", dir });
      const parent = dir.replace(/[\\/][^\\/]*$/, "");
      if (!parent || parent === dir) break;
      dir = parent;
    }
  }
  return out;
}

export interface Move {
  from: string;
  to?: string;
}

/**
 * Expand deleted/renamed paths into per-file work using the known (analyzed) file list.
 * A path that is neither a known file, a known directory, nor a source file is an unknown directory: `workspace` asks for a full re-analysis.
 */
export function expandMoves(moves: Move[], known: readonly string[]): { gone: string[]; added: string[]; workspace: boolean } {
  const kn = known.map(normalizePath);
  const gone = new Set<string>();
  const added = new Set<string>();
  let workspace = false;
  for (const m of moves) {
    const from = normalizePath(m.from);
    const to = m.to === undefined ? undefined : normalizePath(m.to);
    const under = kn.filter((k) => k.startsWith(`${from}/`));
    if (kn.includes(from) || (under.length === 0 && isSource(from))) {
      gone.add(from);
      if (to && isSource(to)) added.add(to);
    } else if (under.length > 0) {
      for (const k of under) {
        gone.add(k);
        if (to) added.add(`${to}${k.slice(from.length)}`);
      }
    } else workspace = true;
  }
  return { gone: [...gone], added: [...added], workspace };
}

export interface DeadFunction {
  name: string;
  file_path: string;
  line: number;
  end_line?: number;
  confidence: "high" | "medium" | "low";
  reason: string;
}
export interface ImpactTest {
  name: string;
  file_path: string;
  node_id: string;
}
export interface ImpactResult {
  tests: ImpactTest[];
  unmapped: string[];
  /** Human labels (`name in file:line`) for `unmapped`; absent on older backends. */
  unmapped_names?: string[];
  run_all: boolean;
  /** Why everything must run, when the backend can tell. */
  reason?: string | null;
  mode?: "safe" | "fast";
  /** Fast mode blind spots, or why fast fell back to safe. */
  mode_note?: string | null;
}
export interface DeadDiagnostic {
  file: string;
  /** 0-based inclusive line range. */
  startLine: number;
  endLine: number;
  message: string;
}

/** Dead functions worth fading: high and medium confidence only (low is plausibly reached dynamically). */
export function deadDiagnostics(fns: readonly DeadFunction[]): DeadDiagnostic[] {
  return fns
    .filter((f) => f.confidence === "high" || f.confidence === "medium")
    .map((f) => {
      const startLine = Math.max(0, f.line - 1);
      return {
        file: f.file_path,
        startLine,
        endLine: Math.max(startLine, (f.end_line ?? f.line) - 1),
        message: `${f.name} is a dead-code candidate (${f.confidence} confidence): ${f.reason}`,
      };
    });
}

const shellQuote = (s: string): string => (/^[\w@%+=:,./#-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`);

/** One pytest command line for the given node ids (deduplicated, shell-quoted). */
export function pytestCommand(nodeIds: readonly string[]): string {
  return ["pytest", ...[...new Set(nodeIds)].map(shellQuote)].join(" ");
}

/** Non-empty lines of `git diff --name-only` output. */
export function parseChangedFiles(stdout: string): string[] {
  return stdout.split("\n").map((l) => l.trim()).filter(Boolean);
}

/** Test impact with `base`; a server that cannot sandbox git (501) is asked again without it,
 * which answers "run all". */
export async function impactWithFallback<T>(ask: (base?: string) => Promise<T>, base: string): Promise<T> {
  try {
    return await ask(base);
  } catch (e) {
    if (e instanceof AxiomError && e.status === 501) return ask();
    throw e;
  }
}

/** Files changed against HEAD, untracked ones included. `git` runs in the workspace folder. */
export async function workingTreeChanges(git: (...args: string[]) => Promise<string>): Promise<string[]> {
  const verbatim = ["-c", "core.quotePath=false"];
  const out = await Promise.all([
    // --no-renames: the old name of a renamed file must be listed too
    git(...verbatim, "diff", "--name-only", "--no-renames", "--relative", "HEAD"),
    git(...verbatim, "ls-files", "--others", "--exclude-standard"),
  ]);
  return [...new Set(out.flatMap(parseChangedFiles))];
}

/** `<dashboardUrl>/insights` without doubling the slash. */
export function insightsUrl(dashboardUrl: string): string {
  return `${dashboardUrl.replace(/\/+$/, "")}/insights`;
}

/** Warning for a run-everything impact result; prefers readable labels over raw function ids. */
export function runAllMessage(r: ImpactResult): string {
  const names = r.unmapped_names ?? r.unmapped;
  if (r.reason) return `Run the full suite: ${r.reason}.`;
  return `Run the full suite. ${names.length} changed function(s) have no covering test (${names.slice(0, 3).join(", ")}).`;
}

export interface BreakRow {
  function: string;
  file: string;
  line: number;
}
/** What `axiom break` saw: callers that fail with the function, callers that cope, and mere predictions. */
export interface BreakResult {
  breaks: BreakRow[];
  copes: BreakRow[];
  possible: BreakRow[];
  tests_run: number;
  tests_failed: string[];
  complete: boolean;
}

export function breakTitle(name: string, r: BreakResult): string {
  const seen = `${r.breaks.length} caller(s) broke with ${name}, ${r.tests_failed.length} of ${r.tests_run} tests failed`;
  return r.complete ? seen : `INCOMPLETE, more may break: ${seen}`;
}

/** Quick-pick rows, proven ones first; never empty, so that "nothing broke" is said too. */
export function breakItems(r: BreakResult): { label: string; description: string; row?: BreakRow }[] {
  const rows = (found: BreakRow[], icon: string, what: string) => found.map((row) => ({ label: `$(${icon}) ${row.function}`, description: `${what} | ${row.file}:${row.line}`, row }));
  const all = [...rows(r.breaks, "error", "breaks (seen)"), ...rows(r.copes, "shield", "copes (seen)"), ...rows(r.possible, "question", "may break (predicted)")];
  return all.length > 0 ? all : [{ label: "No caller broke", description: "" }];
}

/** How the live socket treats a close code from the server (see axiom/main.py). */
export function liveClose(code: number): { reconnect: boolean; message?: string } {
  if (code === 4430) {
    return { reconnect: false, message: "AXIOM: this project's folder is outside your allowed roots. Ask an administrator, or delete the project." };
  }
  return { reconnect: code !== 4401 && code !== 4404 };
}

export interface SearchHitLike {
  label: string;
  file_path: string;
  start_line: number;
}

/** Quick-pick rows for code search results, in ranking order. */
export function searchItems<T extends SearchHitLike>(r: { results: T[] }): { label: string; description: string; hit: T }[] {
  return r.results.map((hit) => ({ label: hit.label, description: `${hit.file_path}:${hit.start_line}`, hit }));
}

/** Quick-pick title; says when the ranking is by words only, and how to fix that. */
export function searchTitle(r: { semantic: boolean; hint?: string | null }): string {
  return r.semantic ? "AXIOM search" : `AXIOM search (word match only: ${r.hint || "no embedding model"})`;
}

/** What `POST /analyze/save` says about one function of the saved file. */
export interface SavedFunction {
  id: string;
  label: string;
  start_line: number;
  end_line: number;
  risk_score: number;
  signals: string[];
  /** Blast radius size; 0 when the server did not compute it (not edited). */
  affected: number;
  callers: string[];
}

export interface SaveReport {
  version: number;
  graph_version: number;
  failed: boolean;
  functions: SavedFunction[];
  risk_changes: { id: string; file_path: string; risk_score: number }[];
}

/** Diagnostic text for a function, or undefined when there is nothing to report. */
export function riskMessage(
  n: { label: string; risk_score: number; affected?: number; callers?: string[] },
  warn: number,
): string | undefined {
  const affected = n.affected ?? 0;
  const names = n.callers?.join(", ") ?? "";
  const more = affected > (n.callers?.length ?? 0) ? ", ..." : "";
  const blast = affected ? ` (can break ${affected} caller${affected === 1 ? "" : "s"}: ${names}${more})` : "";
  if (n.risk_score >= warn) return `AXIOM risk ${n.risk_score.toFixed(2)}: ${n.label}${blast}`;
  return affected ? `AXIOM impact: ${n.label}${blast}` : undefined;
}

/** Remembers the newest save sent for each file, so that an older reply is dropped. */
export class SaveOrder {
  private readonly latest = new Map<string, number>();
  private sequence = 0;

  /** Record a save about to be sent; returns its version. */
  send(file: string): number {
    this.latest.set(file, ++this.sequence);
    return this.sequence;
  }

  isLatest(file: string, version: number): boolean {
    return this.latest.get(file) === version;
  }
}
