// util.test.ts — unit tests for pure extension helpers: path matching, debounce, error mapping, backoff, ws url.
import { afterEach, describe, expect, it, vi } from "vitest";
import { AxiomError, backoffDelay, breakItems, breakTitle, deadDiagnostics, insightsUrl, parseChangedFiles, pytestCommand, runAllMessage, expandMoves, bestMatch, debounceByKey, describeError, findVenvLaunchers, formatStatus, isInside, liveClose, riskBand, workingTreeChanges, toRelative, wsUrl, SOURCE_EXTS, impactWithFallback, riskMessage, SaveOrder } from "./util";

afterEach(() => vi.useRealTimers());

describe("bestMatch", () => {
  it("does not match across file-name suffixes", () => {
    expect(bestMatch("/repo/domain.py", ["main.py"])).toBeUndefined();
    expect(bestMatch("/repo/main.py", ["domain.py"])).toBeUndefined();
  });
  it("matches relative keys on a separator boundary and prefers the longest", () => {
    expect(bestMatch("/repo/a/main.py", ["main.py", "a/main.py", "b/main.py"])).toBe("a/main.py");
    expect(bestMatch("C:\\repo\\a\\main.py", ["a/main.py"])).toBe("a/main.py");
  });
  it("matches absolute keys exactly, and via workspace root", () => {
    expect(bestMatch("/repo/x.py", ["/repo/x.py"])).toBe("/repo/x.py");
    expect(bestMatch("/repo/x.py", ["/other/x.py"])).toBeUndefined();
    expect(toRelative("/repo/src/x.py", "/repo")).toBe("src/x.py");
    expect(bestMatch("/repo/src/x.py", ["/repo/src/x.py"], "/repo")).toBe("/repo/src/x.py");
  });
});

describe("debounceByKey", () => {
  it("runs only the last call per key", () => {
    vi.useFakeTimers();
    const fn = vi.fn();
    const d = debounceByKey(fn, 500);
    d.call("a", 1);
    d.call("a", 2);
    d.call("b", 3);
    vi.advanceTimersByTime(499);
    expect(fn).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(fn.mock.calls).toEqual([["a", 2], ["b", 3]]);
  });
});

describe("describeError / helpers", () => {
  it("maps by typed status, never substring", () => {
    expect(describeError(new AxiomError("path /x/404/y", 500))).toContain("500");
    expect(describeError(new AxiomError("x", 401))).toMatch(/token/);
    expect(describeError(new AxiomError("x", 404))).toMatch(/not found/);
    expect(describeError(new AxiomError("No graph — run analysis first", 409))).toMatch(/Analyze Workspace/);
    expect(describeError(new AxiomError("Another function is being broken: wait", 409))).toContain("being broken");
  });
  it("backoff, ws url, risk band", () => {
    expect(backoffDelay(2)).toBe(2000);
    expect(backoffDelay(30)).toBe(15_000);
    expect(wsUrl("https://h:8000/", "a b")).toBe("wss://h:8000/ws/a%20b");
    expect(riskBand(0.7)).toBe("high");
    expect(riskBand(0.69)).toBe("med");
    expect(riskBand(0.4)).toBe("med");
    expect(riskBand(0.39)).toBe("low");
    expect(isInside("/r/a/b.py", "/r")).toBe(true);
    expect(isInside("/rx/b.py", "/r")).toBe(false);
  });
});

describe("expandMoves", () => {
  const known = ["/r/pkg/a.py", "/r/pkg/sub/b.py", "/r/c.py"];
  it("single file delete and rename", () => {
    expect(expandMoves([{ from: "/r/c.py" }], known)).toEqual({ gone: ["/r/c.py"], added: [], workspace: false });
    expect(expandMoves([{ from: "/r/c.py", to: "/r/d.py" }], known)).toEqual({ gone: ["/r/c.py"], added: ["/r/d.py"], workspace: false });
  });
  it("known directory expands to its files, rename maps the new paths", () => {
    expect(expandMoves([{ from: "/r/pkg", to: "/r/lib" }], known)).toEqual({
      gone: ["/r/pkg/a.py", "/r/pkg/sub/b.py"],
      added: ["/r/lib/a.py", "/r/lib/sub/b.py"],
      workspace: false,
    });
  });
  it("unknown directory falls back to workspace", () => {
    expect(expandMoves([{ from: "/r/other" }], known).workspace).toBe(true);
  });
});

describe("formatStatus", () => {
  it("shows score and 7d delta", () => {
    expect(formatStatus(0.91, 0.04)).toBe("AXIOM 0.91 ▲0.04 (7d)");
    expect(formatStatus(0.5, -0.1)).toBe("AXIOM 0.50 ▼0.10 (7d)");
    expect(formatStatus(0.5, 0)).toBe("AXIOM 0.50");
  });
});

describe("insights helpers", () => {
  const fn = (confidence: "high" | "medium" | "low", line = 5, end_line?: number) => ({ name: "f", file_path: "a.py", line, end_line, confidence, reason: "no callers" });
  it("maps only high/medium dead functions to 0-based ranges", () => {
    const d = deadDiagnostics([fn("high", 5, 9), fn("medium"), fn("low")]);
    expect(d).toHaveLength(2);
    expect(d[0]).toMatchObject({ file: "a.py", startLine: 4, endLine: 8 });
    expect(d[1]).toMatchObject({ startLine: 4, endLine: 4 });
  });
  it("builds a deduplicated, quoted pytest command", () => {
    expect(pytestCommand(["t/a.py::T::test_x", "t/a.py::T::test_x", "t/b c.py::test_y"])).toBe("pytest t/a.py::T::test_x 't/b c.py::test_y'");
    expect(pytestCommand(["it's.py"])).toBe(`pytest 'it'\\''s.py'`);
  });
  it("parses changed files and the insights url", () => {
    expect(parseChangedFiles("a.py\n\n b/c.py \n")).toEqual(["a.py", "b/c.py"]);
    expect(insightsUrl("http://x:5173//")).toBe("http://x:5173/insights");
  });
  // Shapes copied from a real `axiom serve` response.
  it("maps a real dead-code item and a real impact result", () => {
    const real = { function_id: "sha256:81ea", name: "_old_parse", qualified_name: "_old_parse", file_path: "b.py", line: 10, confidence: "high" as const, reason: "private, no callers or references", end_line: 12 };
    expect(deadDiagnostics([real])[0]).toMatchObject({ file: "b.py", startLine: 9, endLine: 11 });
    const impact = { tests: [], unmapped: ["sha256:1554"], unmapped_names: ["helper in b.py:4"], run_all: true };
    expect(runAllMessage(impact)).toBe("Run the full suite. 1 changed function(s) have no covering test (helper in b.py:4).");
    expect(runAllMessage({ tests: [], unmapped: ["sha256:1554"], run_all: true })).toContain("sha256:1554");
  });
  it("finds workspace .venv launchers in folder and parents, axiom before python", () => {
    const have = new Set(["/p/app/.venv/bin/python", "/p/.venv/bin/axiom", "/p/.venv/bin/python"]);
    const found = findVenvLaunchers(["/p/app"], (f) => have.has(f), false);
    expect(found.map((f) => [f.cmd, f.kind])).toEqual([["/p/app/.venv/bin/python", "python"], ["/p/.venv/bin/axiom", "axiom"]]);
    expect(findVenvLaunchers(["/p/app"], () => false, false)).toEqual([]);
  });
});

describe("source extensions", () => {
  it("covers ES and CommonJS module suffixes", () => {
    for (const ext of ["mjs", "cjs", "mts", "cts"]) expect(SOURCE_EXTS).toContain(ext);
  });
});

describe("liveClose", () => {
  it("tells the user when the project root is disallowed", () => {
    expect(liveClose(4430).reconnect).toBe(false);
    expect(liveClose(4430).message).toContain("outside your allowed roots");
  });
  it("stays quiet otherwise and reconnects only after a dropped link", () => {
    expect(liveClose(4401)).toEqual({ reconnect: false });
    expect(liveClose(4404)).toEqual({ reconnect: false });
    expect(liveClose(1006)).toEqual({ reconnect: true });
  });
});

describe("workingTreeChanges", () => {
  it("lists edits, both sides of a rename and untracked files once each", async () => {
    const calls: string[][] = [];
    const git = async (...args: string[]) => {
      calls.push(args);
      return args.includes("ls-files") ? "new.py\nsrc/x.py\n" : "src/x.py\nold.py\n";
    };
    expect(await workingTreeChanges(git)).toEqual(["src/x.py", "old.py", "new.py"]);
    expect(calls.flat()).toEqual(expect.arrayContaining(["--no-renames", "--relative", "--others", "--exclude-standard"]));
  });
});

describe("runAllMessage", () => {
  it("shows the backend's reason when there is one", () => {
    const r = { tests: [], unmapped: [], run_all: true, reason: "changed code runs at import/collection" };
    expect(runAllMessage(r)).toBe("Run the full suite: changed code runs at import/collection.");
  });
});

describe("impactWithFallback", () => {
  it("asks again without a base when the server cannot sandbox git", async () => {
    const bases: (string | undefined)[] = [];
    const ask = async (base?: string) => {
      bases.push(base);
      if (base) throw new AxiomError("no Landlock", 501);
      return "run all";
    };
    expect(await impactWithFallback(ask, "HEAD")).toBe("run all");
    expect(bases).toEqual(["HEAD", undefined]);
  });
  it("passes other errors on", async () => {
    const ask = async () => Promise.reject(new AxiomError("bad ref", 422));
    await expect(impactWithFallback(ask, "HEAD")).rejects.toThrow("bad ref");
  });
});

describe("riskMessage", () => {
  const at = (risk_score: number, affected = 0, callers: string[] = []) => riskMessage({ label: "f", risk_score, affected, callers }, 0.5);
  it("is silent for a safe function nobody is said to depend on", () => expect(at(0.1)).toBeUndefined());
  it("names the callers at stake", () => {
    expect(at(0.72, 5, ["a", "b", "c"])).toBe("AXIOM risk 0.72: f (can break 5 callers: a, b, c, ...)");
    expect(at(0.1, 1, ["a"])).toBe("AXIOM impact: f (can break 1 caller: a)");
  });
});

describe("SaveOrder", () => {
  it("drops the reply to a save that a newer one overtook", () => {
    const order = new SaveOrder();
    const first = order.send("a.py");
    const other = order.send("b.py");
    const second = order.send("a.py");
    expect(order.isLatest("a.py", first)).toBe(false);
    expect(order.isLatest("a.py", second)).toBe(true);
    expect(order.isLatest("b.py", other)).toBe(true);
  });
});

describe("break results", () => {
  const row = (name: string) => ({ function: name, file: "a.py", line: 3 });
  const result = { breaks: [row("b")], copes: [row("c")], possible: [row("p")], tests_run: 4, tests_failed: ["t"], complete: true };
  it("lists what was seen before what is predicted", () => {
    expect(breakItems(result).map((i) => i.description)).toEqual(["breaks (seen) | a.py:3", "copes (seen) | a.py:3", "may break (predicted) | a.py:3"]);
    expect(breakItems({ ...result, breaks: [], copes: [], possible: [] })).toEqual([{ label: "No caller broke", description: "" }]);
  });
  it("says so when the run did not finish", () => {
    expect(breakTitle("f", result)).toBe("1 caller(s) broke with f, 1 of 4 tests failed");
    expect(breakTitle("f", { ...result, complete: false })).toMatch(/^INCOMPLETE/);
  });
});
