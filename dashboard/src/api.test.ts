// api.test.ts — unit tests for API error mapping, 401 notification and detail normalization.
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, authEvents, describeError, normalizeClones, normalizeCycles, normalizeDeadCode, normalizeDetail, normalizeHotspots, normalizeModules, normalizeSimilar, normalizeSummary, isNoGraph, request } from "./api";
import fixture from "./fixtures/insights-real.json";
import { cycleEdges } from "./lib/insights";

afterEach(() => vi.unstubAllGlobals());

function stubFetch(res: Response | Error) {
  vi.stubGlobal("sessionStorage", { getItem: () => null });
  vi.stubGlobal("fetch", vi.fn(() => (res instanceof Error ? Promise.reject(res) : Promise.resolve(res))));
}

describe("describeError", () => {
  it("maps statuses to messages", () => {
    expect(describeError(new ApiError("x", 401))).toMatch(/Authentication/);
    for (const said of ["No graph — run analysis first", "No analysis yet — run /analyze/workspace first", "Project has not been analyzed yet"])
      expect(describeError(new ApiError(said, 409))).toMatch(/^No graph yet/);
    expect(describeError(new ApiError("root_path overlaps a project", 409))).toBe("root_path overlaps a project");
    expect(describeError(new ApiError("boom", 500))).toBe("Backend error 500: boom");
    expect(describeError(new ApiError("offline", 0))).toBe("offline");
    expect(describeError(new Error("plain"))).toBe("plain");
  });
});

describe("isNoGraph", () => {
  it("accepts 409 and 404 No graph only", () => {
    expect(isNoGraph(new ApiError("x", 409))).toBe(true);
    expect(isNoGraph(new ApiError("No graph", 404))).toBe(true);
    expect(isNoGraph(new ApiError("Unknown function", 404))).toBe(false);
    expect(isNoGraph(new Error("No graph"))).toBe(false);
  });
});

describe("request", () => {
  it("throws typed error with status and emits unauthorized on 401", async () => {
    stubFetch(new Response(JSON.stringify({ detail: "nope" }), { status: 401 }));
    const seen = vi.fn();
    authEvents.addEventListener("unauthorized", seen);
    await expect(request("/x")).rejects.toMatchObject({ status: 401, message: "nope" });
    expect(seen).toHaveBeenCalledOnce();
    authEvents.removeEventListener("unauthorized", seen);
  });
  it("maps network failure to status 0", async () => {
    stubFetch(new TypeError("fetch failed"));
    await expect(request("/x")).rejects.toMatchObject({ status: 0 });
  });
});

describe("normalizeDetail", () => {
  it("prefers signal_names for chips and folds the signals map into metrics", () => {
    const d = normalizeDetail({ id: "a", label: "f", signals: { fan_in: 2 }, signal_names: ["eval"], metrics: { loc: 9 } });
    expect(d.signals).toEqual(["eval"]);
    expect(d.metrics).toEqual({ loc: 9, fan_in: 2 });
  });

  it("accepts alternate field names and string refs", () => {
    const d = normalizeDetail({ function_id: "a", function_name: "f", callers: ["b", { function_id: "c", function_name: "g" }] });
    expect(d.id).toBe("a");
    expect(d.label).toBe("f");
    expect(d.callers).toEqual([
      { id: "b", label: "b" },
      { id: "c", label: "g", file_path: undefined },
    ]);
  });
});

describe("insights normalizers vs a real `axiom serve` response", () => {
  const real = fixture as Record<string, unknown>;
  it("summary", () => {
    const s = normalizeSummary(real[""] as Record<string, unknown>);
    expect(s).toMatchObject({ cycles: 1, largestCycle: 2, deadFiles: 1, cloneGroups: 1, topHotspot: "run", mostUnstable: "b.py" });
    expect(s.dead).toEqual({ high: 1, medium: 3, low: 0 });
  });
  it("dead code keeps names, lines and confidence", () => {
    const d = normalizeDeadCode(real["/deadcode"] as Record<string, unknown>);
    expect(d.functions[0]).toMatchObject({ name: "_old_parse", file_path: "b.py", line: 10, confidence: "high" });
    expect(d.deadFiles[0].file_path).toBe("c.py");
  });
  it("cycle path is not closed, so the cut edge b.py -> a.py is found exactly once", () => {
    const [c] = normalizeCycles(real["/cycles"]);
    expect(c.path).toEqual(["a.py", "b.py"]);
    expect(c.suggestions).toMatchObject([{ source: "b.py", target: "a.py" }]);
    const cut = cycleEdges(c.path, c.suggestions).filter((e) => e.cut);
    expect(cut).toMatchObject([{ from: "b.py", to: "a.py" }]);
    expect(cycleEdges(c.path, c.suggestions)).toHaveLength(2);
  });
  it("hotspots, modules and clones (source_text becomes source)", () => {
    expect(normalizeHotspots(real["/hotspots"])[0]).toMatchObject({ name: "run", fan_in: 2 });
    expect(normalizeModules(real["/modules"] as Record<string, unknown>).edges).toHaveLength(2);
    const [g] = normalizeClones(real["/clones"]);
    expect(g.members.map((m) => m.name)).toEqual(["total_a", "total_b"]);
    expect(g.members[0].source).toContain("def total_a");
  });
});

describe("normalizeSimilar", () => {
  it("keeps rank order and the semantic flag, drops malformed rows, tolerates junk", () => {
    const rows = [{ function_id: "b", label: "g", risk_score: 0.5 }, { label: "bad" }, null, { function_id: "a" }];
    const r = normalizeSimilar({ semantic: true, results: rows });
    expect(r.semantic).toBe(true);
    expect(r.results.map((x) => x.function_id)).toEqual(["b", "a"]);
    expect(normalizeSimilar({ results: rows }).semantic).toBe(false);
    for (const junk of [{}, [], null]) expect(normalizeSimilar(junk)).toEqual({ semantic: false, results: [] });
  });
});

describe("search", () => {
  it("waits for a cold embedding model", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("sessionStorage", { getItem: () => null });
    vi.stubGlobal("fetch", vi.fn((_url: string, init: RequestInit) =>
      new Promise<Response>((resolve, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        setTimeout(() => resolve(new Response(JSON.stringify({ semantic: true, indexed: 0, total: 0, results: [] }))), 90_000);
      }),
    ));
    const answer = expect(api.search("p", "q")).resolves.toMatchObject({ semantic: true });
    await vi.advanceTimersByTimeAsync(90_000);
    await answer;
    vi.useRealTimers();
  });
});
