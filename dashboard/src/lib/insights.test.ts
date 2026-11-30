// insights.test.ts — unit tests for matrix ordering, instability colour scale, cycle-edge highlighting, score parts, diff, normalizers.
import { describe, expect, it } from "vitest";
import { normalizeCycles, type ModuleNode } from "../api";
import { unifiedDiff } from "./diff";
import { cycleEdges, instabilityColor, matrixCells, orderFiles, scoreParts } from "./insights";

const n = (file: string, instability = 0): ModuleNode => ({ file, functions: 1, fan_in: 0, fan_out: 0, instability, avg_risk: 0 });

describe("matrix", () => {
  it("orders by package then file and maps edges to cells", () => {
    const order = orderFiles([n("b/z.py"), n("a/y.py"), n("top.py"), n("a/x.py")]);
    expect(order.map((o) => o.file)).toEqual(["top.py", "a/x.py", "a/y.py", "b/z.py"]);
    expect(matrixCells(order, [{ source: "a/x.py", target: "b/z.py", weight: 2 }, { source: "a/x.py", target: "gone.py", weight: 1 }])).toEqual([{ row: 1, col: 3, weight: 2 }]);
  });
});

describe("instabilityColor", () => {
  it("hits the stops, interpolates and clamps", () => {
    expect(instabilityColor(0)).toBe("rgb(56,189,248)");
    expect(instabilityColor(0.5)).toBe("rgb(251,191,36)");
    expect(instabilityColor(1)).toBe("rgb(248,113,113)");
    expect(instabilityColor(-3)).toBe(instabilityColor(0));
    expect(instabilityColor(9)).toBe(instabilityColor(1));
    expect(instabilityColor(NaN)).toBe(instabilityColor(0));
  });
});

describe("cycleEdges", () => {
  it("closes the loop and flags suggested cuts", () => {
    const e = cycleEdges(["a", "b", "c"], [{ source: "c", target: "a", hint: "move helper" }]);
    expect(e.map((x) => [x.from, x.to, x.cut])).toEqual([["a", "b", false], ["b", "c", false], ["c", "a", true]]);
    expect(e[2].hint).toBe("move helper");
    expect(cycleEdges(["a"], [])).toEqual([]);
  });
});

describe("scoreParts", () => {
  it("weights 0.4/0.3/0.3 with column-max normalisation", () => {
    const [p, q] = scoreParts([{ pagerank: 2, betweenness: 0, risk_score: 1 }, { pagerank: 1, betweenness: 0, risk_score: 0 }]);
    expect(p).toEqual({ pagerank: 0.4, betweenness: 0, risk: 0.3 });
    expect(q.pagerank).toBeCloseTo(0.2);
  });
});

describe("unifiedDiff", () => {
  it("is empty for identical text and marks changes otherwise", () => {
    expect(unifiedDiff("a\nb", "a\nb")).toBe("");
    expect(unifiedDiff("a\nb", "a\nc").split("\n").slice(3)).toEqual([" a", "+c", "-b"]);
  });
});

describe("normalizeCycles", () => {
  it("sorts by size and tolerates alternative suggestion keys", () => {
    const c = normalizeCycles({ cycles: [{ nodes: ["a", "b"], size: 2, example_path: ["a", "b"] }, { nodes: ["x", "y", "z"], example_path: ["x", "y", "z"], break_suggestions: [{ from: "z", to: "x", reason: "invert" }] }] });
    expect(c[0].size).toBe(3);
    expect(c[0].suggestions).toEqual([{ source: "z", target: "x", hint: "invert" }]);
  });
});
