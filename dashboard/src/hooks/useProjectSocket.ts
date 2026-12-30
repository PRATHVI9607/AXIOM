// useProjectSocket.ts — live project events over /ws/{project_id}: auth frame, backoff reconnect, 25 s ping.
import { useEffect, useState } from "react";
import { authEvents } from "../api";
import { backoffDelay } from "../lib/backoff";
import { parseEvent, type Stage } from "../lib/events";
import { getToken } from "../lib/session";

export interface SocketState {
  status: "idle" | "connecting" | "open" | "reconnecting" | "closed";
  analyzing: boolean;
  progress: { stage: Stage; done: number; total: number } | null;
  /** Bumps on each health_update; consumers refetch when it changes. */
  version: number;
  health: { score: number; functions: number; edges: number } | null;
  failure: { id: number; error: string } | null;
  /** Set when an analysis finished but some files could not be read or parsed. */
  skipped: { id: number; count: number } | null;
  /** Set when the server rejected the page origin; reconnecting cannot help. */
  blocked: string | null;
}

const INITIAL: SocketState = { status: "idle", analyzing: false, progress: null, version: 0, health: null, failure: null, skipped: null, blocked: null };
const PING_MS = 25_000;

export function useProjectSocket(projectId: string | null): SocketState {
  const [state, setState] = useState<SocketState>(INITIAL);

  useEffect(() => {
    if (!projectId) {
      setState(INITIAL);
      return;
    }
    let ws: WebSocket | null = null;
    let attempt = 0;
    let retry: ReturnType<typeof setTimeout> | undefined;
    let ping: ReturnType<typeof setInterval> | undefined;
    let disposed = false;
    let failureId = 0;
    const patch = (p: Partial<SocketState>) => setState((s) => ({ ...s, ...p }));

    const connect = () => {
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${scheme}://${location.host}/ws/${encodeURIComponent(projectId)}`);
      patch({ status: attempt === 0 ? "connecting" : "reconnecting" });
      ws.onopen = () => {
        const token = getToken();
        if (token) ws?.send(JSON.stringify({ type: "auth", token }));
        ping = setInterval(() => ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify({ type: "ping" })), PING_MS);
      };
      ws.onmessage = (m: MessageEvent) => {
        const ev = parseEvent(m.data);
        if (!ev) return;
        switch (ev.type) {
          case "ready":
            attempt = 0;
            patch({ status: "open" });
            break;
          case "analysis_started":
            patch({ analyzing: true, progress: { stage: "parse", done: 0, total: ev.files } });
            break;
          case "analysis_progress":
            patch({ analyzing: true, progress: { stage: ev.stage, done: ev.done, total: ev.total } });
            break;
          case "health_update":
            setState((s) => ({
              ...s,
              analyzing: false,
              progress: null,
              version: Math.max(s.version + 1, ev.version),
              health: { score: ev.score, functions: ev.functions, edges: ev.edges },
              skipped: ev.failed_files?.length ? { id: ++failureId, count: ev.failed_files.length } : s.skipped,
            }));
            break;
          case "analysis_failed":
            patch({ analyzing: false, progress: null, failure: { id: ++failureId, error: ev.error } });
            break;
          default:
        }
      };
      ws.onclose = (ev: CloseEvent) => {
        clearInterval(ping);
        if (disposed) return;
        if (ev.code === 4401) authEvents.dispatchEvent(new Event("unauthorized"));
        if (ev.code === 4403) {
          patch({ status: "closed", blocked: "Live updates blocked: open the dashboard at http://localhost:5173" });
          return;
        }
        if (ev.code === 4401 || ev.code === 4404) {
          patch({ status: "closed" });
          return;
        }
        patch({ status: "reconnecting" });
        retry = setTimeout(connect, backoffDelay(attempt++));
      };
    };
    connect();
    return () => {
      disposed = true;
      clearTimeout(retry);
      clearInterval(ping);
      ws?.close();
    };
  }, [projectId]);

  return state;
}
