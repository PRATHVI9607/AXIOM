// util.ts — pure helpers (no vscode import so they are unit-testable): path matching, debounce, error mapping, risk bands.
export type RiskBand = "low" | "med" | "high";

export function riskBand(score: number): RiskBand {
  return score >= 0.6 ? "high" : score >= 0.3 ? "med" : "low";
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
    if (e.status === 409) return "AXIOM: no graph yet. Run 'AXIOM: Analyze Workspace' first.";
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
