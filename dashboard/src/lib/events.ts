// events.ts — typed WebSocket events and a defensive parser (pure, unit-tested).
export type Stage = "parse" | "embed" | "graph" | "persist";
export type WsEvent =
  | { type: "ready"; version?: number }
  | { type: "pong" }
  | { type: "analysis_started"; job_id: string; files: number; full: boolean }
  | { type: "analysis_progress"; job_id: string; stage: Stage; done: number; total: number }
  | { type: "health_update"; job_id: string; score: number; functions: number; edges: number; elapsed_ms: number; version: number; failed_files?: string[] }
  | { type: "analysis_failed"; job_id: string; error: string }
  | { type: "blast_radius"; target: string; results: unknown[] }
  | { type: "runtime_events"; events: { comm: string; syscall: string; count: number }[] };

const KNOWN = new Set([
  "ready",
  "pong",
  "analysis_started",
  "analysis_progress",
  "health_update",
  "analysis_failed",
  "blast_radius",
  "runtime_events",
]);

export function parseEvent(data: unknown): WsEvent | null {
  if (typeof data !== "string") return null;
  try {
    const v: unknown = JSON.parse(data);
    if (typeof v === "object" && v !== null && "type" in v && KNOWN.has(String((v as { type: unknown }).type))) {
      return v as WsEvent;
    }
  } catch {
    /* malformed frame */
  }
  return null;
}

export interface CloseAction {
  reconnect: boolean;
  /** The token was rejected: ask for a new one. */
  signIn: boolean;
  /** Message for the user when reconnecting cannot help. */
  blocked: string | null;
}

/** What to do when the live socket closes with `code` (see axiom/main.py). */
export function closeAction(code: number): CloseAction {
  const stop = { reconnect: false, signIn: false, blocked: null };
  if (code === 4401) return { ...stop, signIn: true };
  if (code === 4403) return { ...stop, blocked: "Live updates blocked: open the dashboard at http://localhost:5173" };
  if (code === 4404) return stop;
  if (code === 4430) return { ...stop, blocked: "This project's folder is outside your allowed roots. Ask an administrator, or delete the project." };
  return { ...stop, reconnect: true };
}
