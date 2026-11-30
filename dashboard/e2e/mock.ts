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

export interface Mock {
  graphRequests: string[];
  authHeaders: (string | undefined)[];
  state: { down: boolean; needAuth: boolean; noHistory?: boolean };
  ws: () => WebSocketRoute | null;
}

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

export async function mockBackend(page: Page): Promise<Mock> {
  const mock: Mock = { graphRequests: [], authHeaders: [], state: { down: false, needAuth: false }, ws: () => null };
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
    if (p === "/health")
      return json(route, { status: "ok", version: "1.2.3", database: true, ebpf_available: false, embed_provider: "local", air_gapped: false });
    if (p === "/api/v1/projects") return json(route, [{ id: PID, name: "demo", root_path: "/src" }]);
    if (p === `/api/v1/graph/${PID}/health`)
      return json(route, { current_score: 0.62, trend_7d: 0.04, trend_30d: -0.03, history: mock.state.noHistory ? [] : [0.6, 0.58, 0.61, 0.62].map((score, i) => ({ version: i + 1, score, created_at: "2026-11-0" + (i + 1) + "T00:00:00Z" })), high_risk_count: 2, medium_risk_count: 2, low_risk_count: 2 });
    if (p === `/api/v1/graph/${PID}`) {
      mock.graphRequests.push(url.search);
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const nodes = NODES.filter((n) => n.label.includes(q));
      const ids = new Set(nodes.map((n) => n.id));
      return json(route, {
        nodes,
        edges: EDGES.filter((e) => ids.has(e.source) && ids.has(e.target)),
        total_nodes: NODES.length,
        page: 1,
        version: mock.graphRequests.length,
        truncated: false,
      });
    }
    if (p === `/api/v1/graph/${PID}/function/f1`)
      return json(route, {
        id: "f1",
        label: "process_payment",
        file_path: "/src/pay.py",
        start_line: 10,
        end_line: 40,
        risk_score: 0.91,
        callers: [{ id: "f6", label: "handler" }],
        callees: [{ id: "f2", label: "charge_card" }],
        signals: ["shell_injection"], metrics: { fan_in: 1 },
      });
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
