// useProjectSocket.ts — live project events over /ws/{project_id}: auth frame, resync when a page is behind the server, backoff reconnect, 25 s ping.
import { useEffect, useState } from "react";
import { authEvents } from "../api";
import { backoffDelay } from "../lib/backoff";
import { closeAction, parseEvent, type Stage } from "../lib/events";
import { onLoaded, takeStale } from "../lib/freshness";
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
  /** Set when the server refused this socket for good; says why. */
  blocked: string | null;
}

const INITIAL: SocketState = { status: "idle", analyzing: false, progress: null, version: 0, health: null, failure: null, skipped: null, blocked: null };
const PING_MS = 25_000;

/** `session` changes on sign-in: a socket refused for its old token connects again. */
export function useProjectSocket(projectId: string | null, session: number): SocketState {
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

    // The newest version the server told us of. Events sent while we were not listening are gone, and
    // a reply can arrive after them: refetch (once per version) when a page shows an older one.
    let server = 0;
    let resynced = 0;
    const resync = () => {
      if (server <= resynced || !takeStale(projectId, server)) return;
      resynced = server;
      setState((s) => ({ ...s, version: s.version + 1 }));
    };
    const unsubscribe = onLoaded(resync);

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
            // the job we were following may have ended unheard; a running one reports again
            patch({ status: "open", analyzing: false, progress: null });
            server = ev.version ?? server;
            resync();
            break;
          case "analysis_started":
            patch({ analyzing: true, progress: { stage: "parse", done: 0, total: ev.files } });
            break;
          case "analysis_progress":
            patch({ analyzing: true, progress: { stage: ev.stage, done: ev.done, total: ev.total } });
            break;
          case "health_update":
            server = resynced = ev.version; // the bump below refetches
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
        const action = closeAction(ev.code);
        if (action.signIn) authEvents.dispatchEvent(new Event("unauthorized"));
        if (!action.reconnect) {
          patch({ status: "closed", blocked: action.blocked });
          return;
        }
        patch({ status: "reconnecting" });
        retry = setTimeout(connect, backoffDelay(attempt++));
      };
    };
    connect();
    return () => {
      disposed = true;
      unsubscribe();
      clearTimeout(retry);
      clearInterval(ping);
      ws?.close();
    };
  }, [projectId, session]);

  return state;
}
