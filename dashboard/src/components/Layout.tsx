// Layout.tsx — app shell: sidebar nav, breadcrumb header with a search slot, function panel, shortcuts, progress, toast, token prompt.
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router-dom";
import {
  CaretUpDownIcon,
  GaugeIcon,
  GearIcon,
  GraphIcon,
  HexagonIcon,
  LightbulbIcon,
  ListIcon,
  MoonIcon,
  ShieldCheckIcon,
  SidebarSimpleIcon,
  SunIcon,
  XIcon,
} from "@phosphor-icons/react";
import { api, authEvents, type ProjectOut } from "../api";
import { AppContext } from "../context";
import { useBreak } from "../hooks/useBreak";
import { useFunctionPanel } from "../hooks/useFunctionPanel";
import { useProjectSocket } from "../hooks/useProjectSocket";
import { useUrlParams } from "../hooks/useUrlParams";
import { clearCache } from "../lib/queryCache";
import { setTheme, useTheme } from "../lib/theme";
import { TABS } from "../lib/tabs";
import { preloadPage } from "../pages";
import { clearProject, getProject, setProject, setToken } from "../lib/session";
import FunctionPanel from "./FunctionPanel";
import Shortcuts from "./Shortcuts";
import { StatusDot } from "./ui";

const NAV = [
  { to: "/", label: "Overview", end: true, icon: GaugeIcon },
  { to: "/graph", label: "Graph", end: false, icon: GraphIcon },
  { to: "/insights", label: "Insights", end: false, icon: LightbulbIcon },
  { to: "/security", label: "Security", end: false, icon: ShieldCheckIcon },
  { to: "/settings", label: "Settings", end: false, icon: GearIcon },
];
const COLLAPSE_KEY = "axiom_sidebar_collapsed";
const ICON = 20;

/** `search` is the header slot for the global search box. */
export default function Layout({ children, search }: { children: ReactNode; search?: ReactNode }) {
  const [online, setOnline] = useState<boolean | null>(null);
  const [projectId, setPid] = useState<string | null>(getProject());
  const [projects, setProjects] = useState<ProjectOut[]>([]);
  const [switcher, setSwitcher] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem(COLLAPSE_KEY) === "1");
  const [drawer, setDrawer] = useState(false);
  const [needToken, setNeedToken] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const [toast, setToast] = useState<string | null>(null);
  const [session, setSession] = useState(0);
  const socket = useProjectSocket(projectId, session);
  const { pathname } = useLocation();
  const [params, patch] = useUrlParams();
  const [help, setHelp] = useState(false);
  const fid = params.get("fn");
  const panel = useFunctionPanel(projectId, fid, socket.version);
  const breaker = useBreak(projectId);
  const theme = useTheme();
  const openFunction = useCallback((id: string) => patch({ fn: id }, true), [patch]);
  const closeFunction = useCallback(() => patch({ fn: null }), [patch]);
  const closeOnEsc = useCallback(() => {
    if (new URLSearchParams(window.location.search).has("fn")) closeFunction();
  }, [closeFunction]);

  const setProjectId = useCallback(
    (id: string) => {
      setProject(id);
      setPid(id);
      patch({ project: id, fn: null, page: null });
    },
    [patch],
  );
  const dropProject = useCallback(() => {
    clearProject();
    setPid(null);
  }, []);
  const refresh = useCallback(() => setEpoch((n) => n + 1), []);
  const signIn = useCallback(
    (token: string) => {
      setToken(token);
      setNeedToken(false);
      setSession((n) => n + 1);
      refresh();
    },
    [refresh],
  );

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

  // Load the project list; with none stored, adopt the first one the backend knows about.
  useEffect(() => {
    let alive = true;
    api
      .projects()
      .then((ps) => {
        if (!alive) return;
        setProjects(ps);
        // Adopt the first project when none is stored or the stored id is gone.
        if (ps.length && !ps.some((p) => p.id === projectId)) setProjectId(ps[0].id);
        else if (!ps.length && projectId) dropProject();
      })
      .catch(() => undefined); // surfaced by the pages (offline/401 states)
    return () => {
      alive = false;
    };
  }, [projectId, setProjectId, dropProject, epoch]);

  useEffect(() => {
    if (socket.failure) setToast(`Analysis failed: ${socket.failure.error}`);
  }, [socket.failure]);
  useEffect(() => {
    if (socket.skipped) setToast(`${socket.skipped.count} files failed to parse; their results may be missing or out of date.`);
  }, [socket.skipped]);
  useEffect(() => {
    if (socket.blocked) setToast(socket.blocked);
  }, [socket.blocked]);

  useEffect(() => setDrawer(false), [pathname]);
  // a copied URL names its project, so the link restores the same view elsewhere
  useEffect(() => {
    if (projectId && params.get("project") !== projectId) patch({ project: projectId });
  }, [projectId, params, patch]);
  useEffect(() => {
    if (socket.status !== "open") clearCache(); // an analysis may finish while we are not listening
  }, [socket.status]);

  const toggleCollapsed = () =>
    setCollapsed((v) => {
      localStorage.setItem(COLLAPSE_KEY, v ? "0" : "1");
      return !v;
    });

  const submitToken = (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const value = String(new FormData(e.currentTarget).get("token") ?? "").trim();
    if (!value) return;
    signIn(value);
  };

  const pct = socket.progress && socket.progress.total > 0 ? Math.round((socket.progress.done / socket.progress.total) * 100) : 0;
  const current = projects.find((p) => p.id === projectId);
  const projectName = current?.name ?? (projectId ? projectId.slice(0, 8) : "No project");
  // Labels hide only when the rail is collapsed on desktop; the mobile drawer is always expanded.
  const hideLbl = collapsed ? "lg:hidden" : "";
  const page = NAV.find((n) => n.to === pathname);
  const item = fid ? (panel.detail?.label ?? "function") : TABS.find((t) => t.id === params.get("tab"))?.label;

  return (
    <AppContext.Provider value={{ projectId, setProjectId, socket, epoch, refresh, signIn, panel, breaker, openFunction, closeFunction }}>
      <a href="#main" className="sr-only z-50 rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-fg focus:not-sr-only focus:fixed focus:left-3 focus:top-3">
        Skip to content
      </a>

      <div className="fixed inset-x-0 top-0 z-40 flex h-14 items-center gap-3 border-b border-line bg-ink-900 px-4 lg:hidden">
        <button
          type="button"
          aria-label="Menu"
          aria-expanded={drawer}
          aria-controls="sidebar"
          onClick={() => setDrawer((v) => !v)}
          className="grid h-9 w-9 place-items-center rounded-md text-fg-2 transition-colors hover:bg-ink-800"
        >
          <ListIcon size={ICON} aria-hidden />
        </button>
        <span className="text-sm font-semibold text-fg">AXIOM</span>
      </div>

      <aside
        id="sidebar"
        aria-label="Sidebar"
        data-collapsed={collapsed}
        className={`${drawer ? "flex" : "hidden"} fixed inset-x-0 top-14 z-30 max-h-[calc(100dvh-3.5rem)] flex-col overflow-y-auto border-b border-line bg-ink-900 lg:top-0 lg:flex lg:max-h-none lg:overflow-visible lg:border-b-0 lg:border-r ${
          collapsed ? "lg:w-16" : "lg:w-60"
        } lg:inset-x-auto lg:bottom-0 lg:left-0`}
      >
        <div className={`hidden h-14 items-center lg:flex ${collapsed ? "justify-center" : "justify-between px-4"}`}>
          <span className={`flex items-center gap-2 ${collapsed ? "lg:hidden" : ""}`}>
            <HexagonIcon size={ICON} weight="fill" className="text-accent" aria-hidden />
            <span className="text-base font-semibold text-fg">AXIOM</span>
          </span>
          <button
            type="button"
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-pressed={collapsed}
            onClick={toggleCollapsed}
            className="grid h-9 w-9 place-items-center rounded-md text-fg-2 transition-colors hover:bg-ink-800"
          >
            <SidebarSimpleIcon size={ICON} aria-hidden />
          </button>
        </div>

        <div className={`relative p-3 ${collapsed ? "lg:px-3" : ""}`}>
          <button
            type="button"
            aria-label="Switch project"
            aria-haspopup="listbox"
            aria-expanded={switcher}
            onClick={() => setSwitcher((v) => !v)}
            className="flex h-10 w-full items-center gap-3 rounded-lg border border-line bg-ink-850 px-2 text-left text-sm text-fg transition-colors hover:border-muted"
          >
            <span className="grid h-6 w-6 shrink-0 place-items-center rounded-md bg-ink-700 text-xs font-medium uppercase">{projectName.slice(0, 1)}</span>
            <span className={`min-w-0 flex-1 truncate ${hideLbl}`}>{projectName}</span>
            <CaretUpDownIcon size={16} aria-hidden className={`shrink-0 text-muted ${hideLbl}`} />
          </button>
          {switcher && (
            <ul
              role="listbox"
              aria-label="Projects"
              className={`mt-1 rounded-lg border border-line bg-ink-850 p-1 ${collapsed ? "lg:absolute lg:left-full lg:top-3 lg:ml-2 lg:mt-0 lg:w-56 lg:shadow-lg" : ""}`}
            >
              {projects.length === 0 && <li className="px-2 py-2 text-xs text-muted">No projects yet</li>}
              {projects.map((p) => (
                <li key={p.id} role="option" aria-selected={p.id === projectId}>
                  <button
                    type="button"
                    onClick={() => {
                      setProjectId(p.id);
                      setSwitcher(false);
                    }}
                    className={`flex w-full items-center justify-between gap-2 rounded-md px-2 py-2 text-left text-sm transition-colors hover:bg-ink-700 ${p.id === projectId ? "text-fg" : "text-fg-2"}`}
                  >
                    <span className="truncate">{p.name}</span>
                    {p.id === projectId && <span className="text-xs text-accent">Current</span>}
                  </button>
                </li>
              ))}
              <li role="presentation" className="mt-1 border-t border-line pt-1">
                <NavLink
                  to="/settings"
                  onClick={() => setSwitcher(false)}
                  className="block rounded-md px-2 py-2 text-sm text-accent transition-colors hover:bg-ink-700"
                >
                  + Add project
                </NavLink>
              </li>
            </ul>
          )}
        </div>

        <nav aria-label="Main" className="flex-1 px-3 pb-3">
          <ul className="space-y-1">
            {NAV.map(({ to, label, end, icon: Icon }) => (
              <li key={to}>
                <NavLink
                  to={to}
                  end={end}
                  onPointerEnter={() => void preloadPage(to)}
                  onFocus={() => void preloadPage(to)}
                  aria-label={label}
                  className={({ isActive }) =>
                    `flex h-9 items-center gap-3 rounded-md px-3 text-sm transition-colors ${
                      isActive ? "bg-ink-700 text-fg" : "text-fg-2 hover:bg-ink-800 hover:text-fg"
                    }`
                  }
                >
                  <Icon size={ICON} aria-hidden className="shrink-0" />
                  <span className={hideLbl}>{label}</span>
                </NavLink>
              </li>
            ))}
          </ul>
        </nav>

        <div className="flex flex-col items-start gap-2 border-t border-line p-4">
          <StatusDot compact={collapsed} ok={online === true} label={online === null ? "Connecting" : online ? "Backend online" : "Backend offline"} />
          {projectId && <StatusDot compact={collapsed} ok={socket.status === "open"} label={`Live: ${socket.status}`} />}
        </div>
      </aside>

      <div className={`min-h-dvh pt-14 lg:pt-0 ${collapsed ? "lg:pl-16" : "lg:pl-60"} ${fid ? "xl:pr-[460px]" : ""}`}>
        {socket.analyzing && (
          <div className="sticky top-14 z-20 lg:top-0">
            <div role="progressbar" aria-label="Analysis progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} className="h-1 bg-ink-700">
              {/* width is runtime data; no static Tailwind class can express it */}
              <div className="h-full bg-accent transition-[width]" style={{ width: `${pct}%` }} />
            </div>
            {socket.progress && (
              <div data-testid="progress-label" className="border-b border-line bg-accent-soft px-6 py-2 text-xs text-accent">
                Analyzing: {socket.progress.stage} {socket.progress.done}/{socket.progress.total}
              </div>
            )}
          </div>
        )}
        <header className="flex min-h-14 flex-wrap items-center justify-between gap-3 border-b border-line px-4 py-2 sm:px-6">
          <nav aria-label="Breadcrumb" className="min-w-0">
            <ol className="flex items-center gap-2 text-sm text-muted">
              <li className="max-w-48 truncate">
                <Link to="/" className="transition-colors hover:text-fg">
                  {projectName}
                </Link>
              </li>
              <li aria-hidden>/</li>
              <li aria-current={item ? undefined : "page"} className={item ? "" : "text-fg"}>
                {item ? (
                  <Link to={pathname} className="transition-colors hover:text-fg">
                    {page?.label ?? "Not found"}
                  </Link>
                ) : (
                  (page?.label ?? (pathname === "/login" ? "Sign in" : "Not found"))
                )}
              </li>
              {item && (
                <>
                  <li aria-hidden>/</li>
                  <li aria-current="page" className="max-w-64 truncate text-fg">
                    {item}
                  </li>
                </>
              )}
            </ol>
          </nav>
          <div className="flex items-center gap-3">
            <div data-testid="search-slot">{search}</div>
            <button
              type="button"
              aria-label={theme === "dark" ? "Use light theme" : "Use dark theme"}
              onClick={() => setTheme(theme === "dark" ? "light" : "dark")}
              className="grid h-9 w-9 place-items-center rounded-md border border-line text-fg-2 transition-colors hover:border-muted hover:text-fg"
            >
              {theme === "dark" ? <SunIcon size={16} aria-hidden /> : <MoonIcon size={16} aria-hidden />}
            </button>
            <button type="button" aria-label="Keyboard shortcuts" onClick={() => setHelp(true)} className="grid h-9 w-9 place-items-center rounded-md border border-line text-sm text-fg-2 transition-colors hover:border-muted">
              ?
            </button>
          </div>
        </header>
        <main id="main" tabIndex={-1} key={epoch} className="mx-auto max-w-[1440px] px-4 py-8 outline-none sm:px-6">
          {children}
        </main>
      </div>

      {fid && projectId && (
        <aside aria-label="Function details" className="fixed inset-y-0 right-0 z-40 w-[460px] max-w-full overflow-y-auto border-l border-line bg-ink-900 px-5 py-4">
          <div className="mb-3 flex items-center justify-between gap-3">
            <button type="button" aria-label="Close details" onClick={closeFunction} className="grid h-8 w-8 place-items-center rounded-md text-fg-2 transition-colors hover:bg-ink-800">
              <XIcon size={14} weight="bold" />
            </button>
            {pathname !== "/graph" && (
              <Link to={`/graph?project=${encodeURIComponent(projectId)}&fn=${encodeURIComponent(fid)}`} className="text-xs text-accent hover:underline">
                Show in graph
              </Link>
            )}
          </div>
          <FunctionPanel key={fid} projectId={projectId} detail={panel.detail} analysis={panel.analysis} error={panel.error} onSelect={openFunction} />
        </aside>
      )}

      <Shortcuts open={help} setOpen={setHelp} onClose={closeOnEsc} />

      {toast && (
        <div role="alert" className="fixed bottom-4 right-4 z-50 flex max-w-sm items-start gap-3 rounded-lg border border-risk-crit/40 bg-ink-850 px-4 py-3 text-sm text-fg">
          <span className="flex-1">{toast}</span>
          <button type="button" aria-label="Dismiss" onClick={() => setToast(null)} className="text-muted transition-colors hover:text-fg">
            <XIcon size={14} weight="bold" />
          </button>
        </div>
      )}

      {needToken && pathname !== "/login" && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 p-4">
          <form onSubmit={submitToken} role="dialog" aria-modal="true" aria-labelledby="tok-title" className="w-96 max-w-full space-y-3 rounded-xl border border-line bg-ink-900 p-5">
            <h2 id="tok-title" className="text-sm font-semibold text-fg">
              API token required
            </h2>
            <p className="text-xs leading-5 text-muted">
              The backend rejected the request. Paste an access token or API key. It is kept for this tab only (sessionStorage).
            </p>
            <input
              name="token"
              type="password"
              autoFocus
              aria-label="API token"
              autoComplete="off"
              className="w-full rounded-md border border-line bg-ink-850 px-3 py-2 font-mono text-xs text-fg placeholder:text-muted"
              placeholder="eyJ... or axk_..."
            />
            <div className="flex items-center justify-end gap-2">
              <Link to="/login" className="mr-auto text-xs text-accent hover:underline">
                Sign in with a password
              </Link>
              <button type="button" onClick={() => setNeedToken(false)} className="rounded-md px-3 py-2 text-xs text-fg-2 transition-colors hover:text-fg">
                Cancel
              </button>
              <button type="submit" className="rounded-md bg-accent px-3 py-2 text-xs font-medium text-accent-fg">
                Save token
              </button>
            </div>
          </form>
        </div>
      )}
    </AppContext.Provider>
  );
}
