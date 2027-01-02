// mock.ts — deterministic backend + WebSocket mock for Playwright specs.
import type { Page, Route, WebSocketRoute } from "@playwright/test";

export const PID = "proj-1234567890";

const NODES = [
  { id: "f1", label: "process_payment", risk_score: 0.91, language: "python", file_path: "/src/pay.py", start_line: 10, end_line: 40 },
  { id: "f2", label: "charge_card", risk_score: 0.72, language: "python", file_path: "/src/pay.py", start_line: 50, end_line: 70 },
  { id: "f3", label: "log_event", risk_score: 0.1, language: "python", file_path: "/src/log.py", start_line: 1, end_line: 9 },
  { id: "f4", label: "parse_input", risk_score: 0.4, language: "python", file_path: "/src/io.py", start_line: 3, end_line: 30 },
  { id: "f5", label: "render_page", risk_score: 0.2, language: "python", file_path: "/src/ui.py", start_line: 5, end_line: 25 },
  { id: "f6", label: "handler", risk_score: 0.55, language: "python", file_path: "/src/api.py", start_line: 8, end_line: 33 },
];
const EDGES = [
  { source: "f6", target: "f1", type: "calls", weight: 1 },
  { source: "f1", target: "f2", type: "calls", weight: 1 },
  { source: "f1", target: "f3", type: "calls", weight: 1 },
  { source: "f6", target: "f4", type: "calls", weight: 1 },
  { source: "f5", target: "f6", type: "calls", weight: 1 },
];

const SIGNALS: Record<string, string[]> = { f1: ["shell_injection"], f2: ["sql_injection"] };

const dup = "def total(items):\n    s = 0\n    for i in items:\n        s += i\n    return s";
export const INSIGHTS: Record<string, unknown> = {
  "": { dead: { high: 2, medium: 1, low: 1 }, unused_imports: 3, dead_files: 1, cycles: 2, largest_cycle: 3, clones: { groups: 1, duplicated_lines: 10 }, top_hotspot: { name: "handler" }, modules: { count: 4, most_unstable: "src/ui.py" } },
  "/deadcode": {
    functions: [
      { function_id: "f3", name: "log_event", qualified_name: "log_event", file_path: "src/log.py", line: 1, confidence: "high", reason: "no references" },
      { function_id: "f4", name: "parse_input", qualified_name: "parse_input", file_path: "src/io.py", line: 3, confidence: "medium", reason: "public, unreferenced" },
      { function_id: "f5", name: "render_page", qualified_name: "render_page", file_path: "src/io.py", line: 40, confidence: "low", reason: "maybe dynamic" },
    ],
    unused_imports: [{ file_path: "src/io.py", line: 1, name: "os", module: "os", confidence: "high" }],
    dead_files: [{ file_path: "src/legacy.py", functions: 2, reason: "nothing imports it" }],
  },
  "/cycles": [
    { nodes: ["src/pay.py", "src/api.py", "src/ui.py"], size: 3, edges: 3, example_path: ["src/pay.py", "src/api.py", "src/ui.py", "src/pay.py"], break_suggestions: [{ source: "src/ui.py", target: "src/pay.py", hint: "Move the shared helper into a new module" }] },
    { nodes: ["a.py", "b.py"], size: 2, edges: 2, example_path: ["a.py", "b.py", "a.py"], break_suggestions: [] },
  ],
  "/hotspots": [
    { function_id: "f6", name: "handler", file_path: "src/api.py", pagerank: 0.2, betweenness: 0.5, fan_in: 1, fan_out: 2, risk_score: 0.55, score: 0.61, parts: { pagerank: 0.2, betweenness: 0.3, risk: 0.17 } },
    { function_id: "f1", name: "process_payment", file_path: "src/pay.py", pagerank: 0.4, betweenness: 0.1, fan_in: 1, fan_out: 2, risk_score: 0.91, score: 0.7, parts: { pagerank: 0.4, betweenness: 0.06, risk: 0.27 } },
  ],
  "/modules": {
    nodes: ["src/api.py", "src/io.py", "src/pay.py", "src/ui.py"].map((file, i) => ({ file, functions: 2, fan_in: i, fan_out: 3 - i, ca: i, ce: 3 - i, instability: i / 3, avg_risk: 0.3 })),
    edges: [{ source: "src/ui.py", target: "src/api.py", weight: 2 }, { source: "src/api.py", target: "src/pay.py", weight: 1 }],
  },
  "/clones": [
    { group_id: "g1", kind: "near", similarity: 0.9, tokens: 50, members: [
      { function_id: "f1", name: "total_a", file_path: "src/a.py", start_line: 1, end_line: 5, source_text: dup },
      { function_id: "f2", name: "total_b", file_path: "src/b.py", start_line: 1, end_line: 5, source_text: dup.replace("s += i", "s += i * 2") },
    ] },
  ],
};

export interface Mock {
  graphRequests: string[];
  requests: string[];
  posts: string[];
  authHeaders: (string | undefined)[];
  state: { breaking?: "slow" | "off" | "fails"; many?: number; down: boolean; needAuth: boolean; noHistory?: boolean; noGraph?: boolean; noProjects?: boolean; createError?: string; noRisks?: boolean; similar?: "none" | "error" | "words"; runtime?: "on" | "error" };
  ws: () => WebSocketRoute | null;
}

const json = (route: Route, body: unknown, status = 200, headers: Record<string, string> = {}) =>
  route.fulfill({ status, contentType: "application/json", headers, body: JSON.stringify(body) });

type Row = Record<string, unknown>;

/** What the server does with sort/order/limit/offset; `name` sorts as text, anything else as a number. */
function pageOf(rows: Row[], p: URLSearchParams): Row[] {
  const sort = p.get("sort");
  const sign = p.get("order") === "asc" ? 1 : -1;
  const sorted = sort && rows[0]?.[sort] !== undefined ? [...rows].sort((a, b) => sign * (Number(a[sort]) - Number(b[sort]) || String(a[sort]).localeCompare(String(b[sort])))) : rows;
  const offset = Number(p.get("offset") ?? 0);
  return sorted.slice(offset, offset + Number(p.get("limit") ?? sorted.length));
}

export async function mockBackend(page: Page): Promise<Mock> {
  const mock: Mock = { graphRequests: [], requests: [], posts: [], authHeaders: [], state: { down: false, needAuth: false }, ws: () => null };
  let socket: WebSocketRoute | null = null;
  mock.ws = () => socket;

  await page.addInitScript((pid) => localStorage.setItem("axiom_project", pid), PID);

  await page.route(/\/(api\/v1\/|health|ready)/, async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.startsWith("/src") || url.pathname.startsWith("/node_modules")) return route.fallback();
    if (mock.state.down) return route.abort("connectionrefused");
    mock.authHeaders.push(route.request().headers()["authorization"]);
    if (mock.state.needAuth && !route.request().headers()["authorization"]) return json(route, { detail: "Not authenticated" }, 401);
    const p = url.pathname;
    mock.requests.push(p + url.search);
    const sp = url.searchParams;
    if (p === "/health")
      return json(route, { status: "ok", version: "1.2.3", database: true, ebpf_available: false, embed_provider: "local", air_gapped: false });
    if (p.startsWith(`/api/v1/insights/${PID}`)) {
      if (mock.state.noGraph) return json(route, { detail: "No graph" }, 409);
      const tail = p.slice(`/api/v1/insights/${PID}`.length);
      let body = INSIGHTS[tail];
      if (body === undefined) return json(route, { detail: "unmocked" }, 404);
      if (tail === "/deadcode") {
        const all = body as Record<"functions" | "unused_imports" | "dead_files", Row[]>;
        const rank: Record<string, number> = { low: 0, medium: 1, high: 2 };
        const min = rank[sp.get("min_confidence") ?? "low"];
        const rows = {
          functions: all.functions.filter((r) => rank[String(r.confidence)] >= min),
          unused_imports: all.unused_imports.filter((r) => rank[String(r.confidence)] >= min),
          dead_files: all.dead_files,
        };
        const section = sp.get("section") ?? "all";
        const out: Record<string, unknown> = { total: Object.fromEntries(Object.entries(rows).map(([k, v]) => [k, v.length])) };
        for (const [k, v] of Object.entries(rows)) out[k] = section === "all" || section === k ? pageOf(v, sp) : [];
        return json(route, out);
      }
      if (Array.isArray(body)) {
        let rows = body as Row[];
        if (tail === "/hotspots" && mock.state.many)
          rows = Array.from({ length: mock.state.many }, (_, i) => ({ ...rows[0], function_id: `h${i}`, name: `hot_${i}`, score: 1 - i / 1000 }));
        return json(route, pageOf(rows, sp), 200, { "x-total-count": String(rows.length) });
      }
      return json(route, body);
    }
    if (p === "/api/v1/projects" && route.request().method() === "POST") {
      mock.posts.push(route.request().postData() ?? "");
      return mock.state.createError ? json(route, { detail: mock.state.createError }, 400) : json(route, { id: PID, name: "new", root_path: "/src" }, 201);
    }
    if (p === "/api/v1/analyze/workspace") {
      mock.posts.push(url.search);
      return json(route, { job_id: "j1", status: "queued", estimated_seconds: 5 });
    }
    if (p === "/api/v1/fs/dirs") {
      const dir = url.searchParams.get("path") ?? "/home/me";
      if (!dir.startsWith("/home")) return json(route, { detail: "path is outside the allowed roots" }, 403);
      const parent = dir === "/home" ? null : dir.slice(0, dir.lastIndexOf("/")) || "/home";
      const dirs = dir === "/home/me" ? ["code", "docs"] : dir === "/home/me/code" ? ["my-service"] : [];
      return json(route, { path: dir, parent, dirs: dirs.map((name) => ({ name, path: `${dir}/${name}` })), roots: ["/home"] });
    }
    if (p === "/api/v1/projects" && mock.state.noProjects) return json(route, []);
    if (p === "/api/v1/projects")
      return json(route, [
        { id: PID, name: "demo", root_path: "/src" },
        { id: "proj-other", name: "billing-api", root_path: "/billing" },
      ]);
    if (mock.state.noGraph && p.startsWith(`/api/v1/graph/${PID}`)) return json(route, { detail: "No graph" }, 404);
    if (p === `/api/v1/graph/${PID}/runtime`) {
      if (mock.state.runtime === "error") return json(route, { detail: "boom" }, 500);
      const on = mock.state.runtime === "on";
      const fid = url.searchParams.get("function_id");
      const traced = { function_id: "f1", label: "process_payment", file_path: "/src/pay.py", syscall_count: 42, categories: { file: 30, net: 12 }, file_access_count: 30, net_connect_count: 12, spawn_count: 0, priv_esc_count: 0, top_paths: ["/etc/payment.conf"] };
      return json(route, { tracer: { enabled: true, connected: on }, functions: on && (!fid || fid === "f1") ? [traced] : [] });
    }
    const health = () => ({ current_score: 0.62, trend_7d: 0.04, trend_30d: -0.03, history: mock.state.noHistory ? [] : [0.6, 0.58, 0.61, 0.62].map((score, i) => ({ version: i + 1, score, created_at: "2026-11-0" + (i + 1) + "T00:00:00Z" })), ...(mock.state.noRisks ? { high_risk_count: 0, medium_risk_count: 0, low_risk_count: 6 } : { high_risk_count: 2, medium_risk_count: 2, low_risk_count: 2 }) });
    if (p === `/api/v1/graph/${PID}/health`) return json(route, health());
    const listed = () =>
      NODES.filter((n) => n.label.includes((sp.get("q") ?? "").toLowerCase())).map((n) => ({
        ...n,
        risk_score: mock.state.noRisks ? 0.15 : n.risk_score,
        signals: mock.state.noRisks ? [] : (SIGNALS[n.id] ?? []),
      }));
    const byRisk = () => listed().sort((a, b) => b.risk_score - a.risk_score || b.end_line - b.start_line - (a.end_line - a.start_line));
    if (p === `/api/v1/graph/${PID}/overview`) {
      const top = byRisk().slice(0, 5).map((n) => ({ ...n, loc: n.end_line - n.start_line + 1, branches: 4 }));
      return json(route, { health: health(), top, total: NODES.length, insights: INSIGHTS[""] });
    }
    if (p === `/api/v1/graph/${PID}/functions`) {
      const items = byRisk();
      return json(route, { items: pageOf(items, new URLSearchParams({ limit: sp.get("limit") ?? "100", offset: sp.get("offset") ?? "0" })), total: items.length, limit: 25, offset: 0 });
    }
    if (p === `/api/v1/graph/${PID}/files`) {
      const files = [...new Set(byRisk().map((n) => n.file_path))].map((file_path) => {
        const fns = byRisk().filter((n) => n.file_path === file_path);
        return { file_path, risk_score: fns[0].risk_score, functions: fns.length, signals: fns.flatMap((n) => n.signals), top_id: fns[0].id, top_name: fns[0].label, top_signals: fns[0].signals };
      });
      return json(route, { items: files, total: files.length, limit: 25, offset: 0 });
    }
    if (p === `/api/v1/graph/${PID}/subgraph`) {
      mock.graphRequests.push(url.search);
      const nodes = listed();
      const ids = new Set(nodes.map((n) => n.id));
      return json(route, {
        nodes,
        edges: EDGES.filter((e) => ids.has(e.source) && ids.has(e.target)),
        total_nodes: nodes.length,
        page: 1,
        version: mock.graphRequests.length,
        truncated: false,
      });
    }
    if (p === `/api/v1/search/${PID}`) {
      if (url.searchParams.get("q") === "boom") return json(route, { detail: "boom" }, 500);
      const asked = url.searchParams.get("q") ?? "";
      if (asked === "slow") await new Promise((r) => setTimeout(r, 600));
      if (asked === "fast") return json(route, { semantic: true, indexed: 6, total: 6, results: [] });
      return json(route, {
        semantic: false,
        indexed: 6,
        total: 6,
        results: [{ function_id: "f2", label: "charge_card", file_path: "/src/pay.py", start_line: 50, score: 0.8, risk_score: 0.72 }],
      });
    }
    const sm = p.match(new RegExp(`^/api/v1/graph/${PID}/function/(f\\d)/similar$`));
    if (sm) {
      if (mock.state.similar === "error") return json(route, { detail: "boom" }, 500);
      if (mock.state.similar === "none" || sm[1] !== "f1") return json(route, { semantic: true, results: [] });
      return json(route, { semantic: mock.state.similar !== "words", results: [{ function_id: "f2", label: "charge_card", file_path: "/src/pay.py", start_line: 50, similarity: 0.87, risk_score: 0.9 }] });
    }
    const fm = p.match(new RegExp(`^/api/v1/graph/${PID}/function/(f\\d)$`));
    if (fm) {
      const n = NODES.find((x) => x.id === fm[1]);
      if (!n) return json(route, { detail: "unmocked" }, 404);
      return json(route, {
        id: n.id,
        label: n.label,
        file_path: n.file_path,
        start_line: n.start_line,
        end_line: n.end_line,
        risk_score: mock.state.noRisks ? 0.15 : n.risk_score,
        risk_breakdown: mock.state.noRisks ? { complexity: 0.15 } : n.id === "f1" ? { shell_injection: 0.7, complexity: 0.15, runtime: 0.06 } : { complexity: n.risk_score },
        taint: n.id === "f1" ? { "subprocess.run": "tainted", "os.system": "constant" } : {},
        callers: n.id === "f1" ? [{ id: "f6", label: "handler" }] : [],
        callees: n.id === "f1" ? [{ id: "f2", label: "charge_card" }] : [],
        signals: mock.state.noRisks ? [] : (SIGNALS[n.id] ?? []),
        metrics: { fan_in: 1, loc: n.end_line - n.start_line + 1, branches: 4 },
      });
    }
    if (p === "/api/v1/analyze/break") {
      mock.posts.push(route.request().postData() ?? "");
      if (mock.state.breaking === "off") return json(route, { detail: "start the server with AXIOM_TEST_COMMAND" }, 409);
      return json(route, { job_id: "b1", status: "queued", estimated_seconds: 60 });
    }
    if (p === "/api/v1/analyze/jobs/b1") {
      if (mock.state.breaking === "slow") return json(route, { status: "running", error: null, result: { progress: "broken run 1 (3 tests)" } });
      if (mock.state.breaking === "fails") return json(route, { status: "failed", error: "no test runs this function", result: null });
      const row = (function_id: string, name: string, line: number) => ({ function_id, function: name, file: "src/api.py", line });
      return json(route, {
        status: "done",
        error: null,
        result: { target: "src/pay.py::process_payment", breaks: [row("f6", "handler", 5)], copes: [row("f2", "charge_card", 50)], possible: [], tests_run: 3, tests_failed: ["test_a"], rounds: 12, complete: false, hung: false },
      });
    }
    if (p === "/api/v1/analyze/function")
      return json(route, {
        function_id: "f1",
        function_name: "process_payment",
        risk_score: 0.91,
        analysis_time_ms: 7,
        blast_radius: [
          {
            function_id: "f6",
            function_name: "handler",
            file_path: "/src/api.py",
            risk_score: 0.55,
            failure_path: ["process_payment", "handler"],
            failure_reason: "handler calls process_payment directly",
            path_ids: ["f1", "f6"],
            hops: 1,
          },
        ],
      });
    if (p === `/api/v1/patches/${PID}/generate`)
      return json(route, [
        {
          patch_id: "p1",
          pattern: "bare_except",
          confidence: 0.9,
          verified: true,
          line: 12,
          description: "Catch a specific exception",
          file_path: "/src/pay.py",
          original: "except:",
          patched: "except Exception:",
          diff: "--- a/src/pay.py\n+++ b/src/pay.py\n@@ -12 +12 @@\n-except:\n+except Exception:",
        },
      ]);
    return json(route, { detail: "unmocked" }, 404);
  });

  await page.routeWebSocket(/\/ws\//, (ws) => {
    socket = ws;
    ws.onMessage((m) => {
      if (typeof m === "string" && m.includes('"auth"')) ws.send(JSON.stringify({ type: "ready" }));
    });
    // Servers with auth off send ready without waiting for an auth frame.
    ws.send(JSON.stringify({ type: "ready" }));
  });
  return mock;
}
