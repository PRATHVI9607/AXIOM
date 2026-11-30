// Layout.tsx — sidebar nav, topbar with backend/socket status, analysis progress, failure toast, token prompt.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { NavLink } from "react-router-dom";
import { GaugeIcon, GraphIcon, HexagonIcon, XIcon } from "@phosphor-icons/react";
import { api, authEvents } from "../api";
import { AppContext } from "../context";
import { useProjectSocket } from "../hooks/useProjectSocket";
import { getProject, setProject, setToken } from "../lib/session";
import { StatusDot } from "./ui";

const NAV = [
  { to: "/", label: "Overview", end: true, icon: GaugeIcon },
  { to: "/graph", label: "Intent graph", end: false, icon: GraphIcon },
];

export default function Layout({ children }: { children: ReactNode }) {
  const [online, setOnline] = useState<boolean | null>(null);
  const [projectId, setPid] = useState<string | null>(getProject());
  const [needToken, setNeedToken] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const [toast, setToast] = useState<string | null>(null);
  const socket = useProjectSocket(projectId);

  const setProjectId = useCallback((id: string) => {
    setProject(id);
    setPid(id);
  }, []);

  useEffect(() => {
    const on = () => setNeedToken(true);
    authEvents.addEventListener("unauthorized", on);
    return () => authEvents.removeEventListener("unauthorized", on);
  }, []);

  useEffect(() => {
    let alive = true;
    const ping = async () => {
      try {
        await api.health();
        if (alive) setOnline(true);
      } catch {
        if (alive) setOnline(false);
      }
    };
    void ping();
    const id = setInterval(() => void ping(), 8000);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [epoch]);

  // No stored project: adopt the first one the backend knows about.
  useEffect(() => {
    if (projectId) return;
    let alive = true;
    api
      .projects()
      .then((ps) => alive && ps[0] && setProjectId(ps[0].id))
      .catch(() => undefined); // surfaced by the pages (offline/401 states)
    return () => {
      alive = false;
    };
  }, [projectId, setProjectId, epoch]);

  useEffect(() => {
    if (socket.failure) setToast(`Analysis failed: ${socket.failure.error}`);
  }, [socket.failure]);

  const submitToken = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const value = String(new FormData(e.currentTarget).get("token") ?? "").trim();
    if (!value) return;
    setToken(value);
    setNeedToken(false);
    setEpoch((n) => n + 1);
  };

  const pct = socket.progress && socket.progress.total > 0 ? Math.round((socket.progress.done / socket.progress.total) * 100) : 0;

  return (
    <AppContext.Provider value={{ projectId, setProjectId, socket, epoch }}>
      <div className="flex min-h-dvh">
        <aside className="flex w-52 flex-col border-r border-line bg-ink-900">
          <div className="flex items-center gap-2 px-5 py-5">
            <HexagonIcon size={20} weight="fill" className="text-accent" aria-hidden />
            <span className="text-[15px] font-semibold tracking-tight text-slate-100">AXIOM</span>
          </div>
          <nav aria-label="Main" className="flex-1 space-y-0.5 px-3">
            {NAV.map(({ to, label, end, icon: Icon }) => (
              <NavLink
                key={to}
                to={to}
                end={end}
                className={({ isActive }) =>
                  `flex items-center gap-3 rounded-md px-3 py-2 text-sm ${
                    isActive ? "bg-accent-soft text-accent" : "text-slate-400 hover:bg-ink-850 hover:text-slate-200"
                  }`
                }
              >
                <Icon size={18} weight="bold" aria-hidden />
                {label}
              </NavLink>
            ))}
          </nav>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          <header className="relative flex h-12 items-center justify-between border-b border-line bg-ink-900 px-6">
            <span className="font-mono text-xs text-slate-400">
              {projectId ? `project ${projectId.slice(0, 8)}` : "no project"}
            </span>
            <div className="flex items-center gap-4">
              {projectId && <StatusDot ok={socket.status === "open"} label={`live: ${socket.status}`} />}
              <StatusDot ok={online === true} label={online === null ? "connecting" : online ? "backend online" : "backend offline"} />
            </div>
            {socket.analyzing && (
              <div
                role="progressbar"
                aria-label="Analysis progress"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={pct}
                className="absolute inset-x-0 bottom-0 h-0.5 bg-ink-700"
              >
                {/* width is runtime data; no static Tailwind class can express it */}
                <div className="h-full bg-accent transition-[width]" style={{ width: `${pct}%` }} />
              </div>
            )}
          </header>
          {socket.analyzing && socket.progress && (
            <div data-testid="progress-label" className="border-b border-line bg-accent-soft px-6 py-1.5 text-xs text-accent">
              Analyzing: {socket.progress.stage} {socket.progress.done}/{socket.progress.total}
            </div>
          )}
          <main key={epoch} className="flex-1 overflow-y-auto px-8 py-7">
            <div className="mx-auto max-w-[1280px]">{children}</div>
          </main>
        </div>
      </div>

      {toast && (
        <div role="alert" className="fixed bottom-4 right-4 flex max-w-sm items-start gap-3 rounded-md border border-risk-high/40 bg-ink-850 px-4 py-3 text-sm text-slate-200">
          <span className="flex-1">{toast}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setToast(null)} className="text-slate-500 hover:text-slate-200">
            <XIcon size={14} weight="bold" />
          </button>
        </div>
      )}

      {needToken && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/60">
          <form
            onSubmit={submitToken}
            role="dialog"
            aria-modal="true"
            aria-labelledby="tok-title"
            className="w-96 space-y-3 rounded-lg border border-line bg-ink-900 p-5"
          >
            <h2 id="tok-title" className="text-sm font-semibold text-slate-100">
              API token required
            </h2>
            <p className="text-xs text-slate-500">
              The backend rejected the request. Paste an access token or API key. It is kept for this tab only (sessionStorage).
            </p>
            <input
              name="token"
              type="password"
              autoFocus
              aria-label="API token"
              autoComplete="off"
              className="w-full rounded-md border border-line bg-ink-850 px-3 py-2 font-mono text-xs text-slate-200 placeholder:text-slate-600"
              placeholder="eyJ... or axk_..."
            />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setNeedToken(false)} className="rounded-md px-3 py-1.5 text-xs text-slate-400 hover:text-slate-200">
                Cancel
              </button>
              <button type="submit" className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-fg">
                Save token
              </button>
            </div>
          </form>
        </div>
      )}
    </AppContext.Provider>
  );
}
