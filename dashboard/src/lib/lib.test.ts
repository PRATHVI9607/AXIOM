// lib.test.ts — unit tests for pure helpers: risk bands, reconnect backoff, event parsing, diff classes, simulation, hit grid.
import { describe, expect, it } from "vitest";
import { backoffDelay } from "./backoff";
import { classifyDiffLine } from "./diff";
import { closeAction, parseEvent } from "./events";
import { basename } from "./path";
import { breakdownRows, functionReason } from "./explain";
import { riskBand } from "./risk";
import { formatDelta, sparklinePoints, trendSummary } from "./trend";
import { HitGrid, Simulation } from "./sim";

describe("riskBand", () => {
  it("splits at 0.4, 0.7 and 0.85 (same bands as the CLI)", () => {
    expect(riskBand(0)).toBe("low");
    expect(riskBand(0.39)).toBe("low");
    expect(riskBand(0.4)).toBe("med");
    expect(riskBand(0.69)).toBe("med");
    expect(riskBand(0.7)).toBe("high");
    expect(riskBand(0.84)).toBe("high");
    expect(riskBand(0.85)).toBe("crit");
    expect(riskBand(1)).toBe("crit");
  });
});

describe("backoffDelay", () => {
  it("doubles then caps", () => {
    expect([0, 1, 2, 3].map((n) => backoffDelay(n))).toEqual([500, 1000, 2000, 4000]);
    expect(backoffDelay(20)).toBe(15_000);
    expect(backoffDelay(-3)).toBe(500);
  });
});

describe("parseEvent", () => {
  it("accepts known events and rejects junk", () => {
    expect(parseEvent('{"type":"ready"}')).toEqual({ type: "ready" });
    expect(parseEvent('{"type":"nope"}')).toBeNull();
    expect(parseEvent("not json")).toBeNull();
    expect(parseEvent(new ArrayBuffer(2))).toBeNull();
  });
});

describe("classifyDiffLine", () => {
  it("classifies unified diff lines", () => {
    expect(classifyDiffLine("+++ b/x.py")).toBe("meta");
    expect(classifyDiffLine("@@ -1 +1 @@")).toBe("hunk");
    expect(classifyDiffLine("+a")).toBe("add");
    expect(classifyDiffLine("-a")).toBe("del");
    expect(classifyDiffLine(" a")).toBe("ctx");
  });
});

describe("Simulation + HitGrid", () => {
  it("settles, stays finite, and hit-tests", () => {
    const n = 300;
    const links = Array.from({ length: n - 1 }, (_, i) => [i, i + 1] as const);
    const sim = new Simulation(n, links);
    let ticks = 0;
    while (sim.tick()) ticks++;
    expect(ticks).toBeGreaterThan(10);
    expect(ticks).toBeLessThan(1000);
    expect([...sim.x].every(Number.isFinite)).toBe(true);
    const grid = new HitGrid(sim.x, sim.y);
    expect(grid.nearest(sim.x, sim.y, sim.x[7], sim.y[7], 5)).toBeGreaterThanOrEqual(0);
    expect(grid.nearest(sim.x, sim.y, 1e6, 1e6, 5)).toBe(-1);
  });
});

describe("trend helpers", () => {
  it("sparkline normalises to min/max with padding", () => {
    expect(sparklinePoints([0.5, 1], 100, 30, 5)).toBe("5.0,25.0 95.0,5.0");
    expect(sparklinePoints([1])).toBe("");
    expect(sparklinePoints([0.7, 0.7])).not.toContain("NaN");
  });
  it("formats deltas with sign and arrow, hides ~zero", () => {
    expect(formatDelta(0.04)).toEqual({ arrow: "▲", text: "+0.04", dir: "up" });
    expect(formatDelta(-0.1)).toEqual({ arrow: "▼", text: "-0.10", dir: "down" });
    expect(formatDelta(0)).toBeNull();
    expect(formatDelta(undefined)).toBeNull();
  });
  it("summarises for aria", () => {
    expect(trendSummary(0.91, 0.04)).toBe("Health 0.91, up 0.04 over 7 days");
    expect(trendSummary(0.5, 0)).toBe("Health 0.50, unchanged over 7 days");
  });
});

describe("explain helpers", () => {
  it("functionReason prefers signals, else size", () => {
    expect(functionReason(["sql_injection"], 10, 3)).toBe("Input can reach a SQL query");
    expect(functionReason([], 12, 4)).toBe("12 lines · 4 branches");
    expect(functionReason([], 1)).toBe("1 line");
  });
  it("breakdownRows sorts, drops zeros, explains complexity with metrics", () => {
    const rows = breakdownRows({ complexity: 0.15, sql_injection: 0.5, runtime: 0 }, 40, 9);
    expect(rows.map((r) => r.key)).toEqual(["sql_injection", "complexity"]);
    expect(rows[0].share).toBeCloseTo(0.5 / 0.65);
    expect(rows[1].why).toContain("40 lines and 9 branches");
    expect(breakdownRows({ weird_thing: 0.2 }, 1)[0].title).toBe("weird thing");
  });
  it("basename handles slashes", () => {
    expect(basename("/home/me/code/svc/")).toBe("svc");
    expect(basename("C:\\work\\app")).toBe("app");
    expect(basename("/")).toBe("");
  });
});

describe("closeAction", () => {
  it("explains a disallowed project root without asking for a new token", () => {
    const action = closeAction(4430);
    expect(action).toMatchObject({ reconnect: false, signIn: false });
    expect(action.blocked).toContain("outside your allowed roots");
  });
  it("asks for a token only on 4401 and reconnects after a dropped link", () => {
    expect(closeAction(4401)).toMatchObject({ reconnect: false, signIn: true });
    expect(closeAction(4404)).toMatchObject({ reconnect: false, signIn: false, blocked: null });
    expect(closeAction(1006).reconnect).toBe(true);
  });
});
