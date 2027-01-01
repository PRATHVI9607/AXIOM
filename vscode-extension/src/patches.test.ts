// patches.test.ts — unit tests for quick-fix helpers and the patch client request shapes.
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ExtensionContext } from "vscode";
import { AxiomClient } from "./axiomClient";
import { applyUnifiedDiff, fixLabel, isStale, selectPatches, type Patch } from "./patches";

vi.mock("vscode", () => ({ workspace: { getConfiguration: () => ({ get: (_k: string, d: unknown) => d }) } }));
afterEach(() => vi.unstubAllGlobals());

const patch = (over: Partial<Patch>): Patch => ({ patch_id: "p", pattern: "sql_injection", line: 3, verified: true, diff: "d", description: null, source: "template", ...over });

describe("selectPatches / labels / staleness", () => {
  const all = [patch({ patch_id: "u", verified: false }), patch({ patch_id: "v" }), patch({ patch_id: "other", line: 5 }), patch({ patch_id: "nodiff", diff: "" })];
  it("selects by line, or by function span, verified first", () => {
    expect(selectPatches(all, 3).map((p) => p.patch_id)).toEqual(["v", "u"]);
    expect(selectPatches(all, 2, { start_line: 2, end_line: 6 }).map((p) => p.patch_id)).toEqual(["v", "other", "u"]);
    expect(selectPatches(all, 4)).toEqual([]);
  });
  it("labels never offer to apply an unverified patch", () => {
    expect(fixLabel(patch({}))).toBe("AXIOM: Apply fix, checks passed, not proof (sql_injection)");
    expect(fixLabel(patch({ verified: false, source: "llm" }))).toBe("AXIOM: Show fix diff (sql_injection, unverified, LLM)");
  });
  it("detects a changed document", () => {
    expect(isStale("a\n", "a\n")).toBe(false);
    expect(isStale("a \n", "a\n")).toBe(true);
  });
});

describe("applyUnifiedDiff", () => {
  const diff = "--- a/x.py\n+++ b/x.py\n@@ -1,3 +1,4 @@\n+import os\n a\n-b\n+B\n c\n";
  it("applies hunks, normalizing CRLF and keeping a missing final newline", () => {
    expect(applyUnifiedDiff("a\nb\nc\nd\n", diff)).toBe("import os\na\nB\nc\nd\n");
    expect(applyUnifiedDiff("a\r\nb\r\nc", diff)).toBe("import os\na\nB\nc");
  });
  it("applies multiple hunks and Python-style line breaks (form feed)", () => {
    const two = "@@ -1 +1 @@\n-a\n+A\n@@ -3 +3 @@\n-c\n+C\n";
    expect(applyUnifiedDiff("a\nb\nc\n", two)).toBe("A\nb\nC\n");
    expect(applyUnifiedDiff("x\f\ny\n", "@@ -1,3 +1,3 @@\n x\f \n-y\n+Y\n")).toBe("x\f\nY\n");
  });
  it("applies a diff carrying the on-disk BOM to the BOM-less editor text", () => {
    expect(applyUnifiedDiff("a\n", "@@ -1 +1 @@\n-\ufeffa\n+\ufeffb\n")).toBe("b\n");
  });
  it("refuses a mismatched, truncated or empty diff", () => {
    expect(applyUnifiedDiff("a\nchanged\nc\n", diff)).toBeNull();
    expect(applyUnifiedDiff("a\nb\nc\n", diff.slice(0, -3))).toBeNull();
    expect(applyUnifiedDiff("a\n", "")).toBeNull();
  });
});

describe("patch client requests", () => {
  const context = { secrets: { get: async () => "tok" } } as unknown as ExtensionContext;
  const stub = () => {
    const fetch = vi.fn<(url: string, init: RequestInit) => Promise<Response>>(async () => new Response("[]"));
    vi.stubGlobal("fetch", fetch);
    return fetch;
  };
  it("posts generate with the file path and token", async () => {
    const fetch = stub();
    await new AxiomClient(context).generatePatches("p 1", "/r/a.py");
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe("http://localhost:8000/api/v1/patches/p%201/generate");
    expect([init.method, init.body]).toEqual(["POST", JSON.stringify({ file_path: "/r/a.py" })]);
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok" });
  });
  it("posts accept and reject", async () => {
    const fetch = stub();
    const client = new AxiomClient(context);
    await client.setPatchStatus("p", "x/1", "accept");
    await client.setPatchStatus("p", "x/1", "reject");
    expect(fetch.mock.calls.map(([u, i]) => `${i.method} ${u}`)).toEqual([
      "POST http://localhost:8000/api/v1/patches/p/x%2F1/accept",
      "POST http://localhost:8000/api/v1/patches/p/x%2F1/reject",
    ]);
  });
});
