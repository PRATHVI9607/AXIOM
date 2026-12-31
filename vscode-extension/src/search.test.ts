// search.test.ts — the Search Code command's request and response mapping.
import { afterEach, describe, expect, it, vi } from "vitest";
import type * as vscode from "vscode";
import { AxiomClient } from "./axiomClient";
import { searchItems, searchTitle } from "./util";

vi.mock("vscode", () => ({
  workspace: { getConfiguration: () => ({ get: () => "http://localhost:8000/" }) },
}));

const context = { secrets: { get: async () => "token-1" } } as unknown as vscode.ExtensionContext;
const hit = { function_id: "f", label: "charge_card", file_path: "src/pay.py", start_line: 50 };

afterEach(() => vi.unstubAllGlobals());

describe("search code", () => {
  it("sends an encoded, authorised request and returns the body", async () => {
    const body = { semantic: true, hint: null, results: [hit] };
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await expect(new AxiomClient(context).searchCode("p/1", "a&b = c?")).resolves.toEqual(body);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("http://localhost:8000/api/v1/search/p%2F1?q=a%26b%20%3D%20c%3F&k=20");
    expect((init.headers as Record<string, string>).Authorization).toBe("Bearer token-1");
  });

  it("waits for a cold embedding model", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", (_url: string, init: RequestInit) =>
      new Promise<Response>((resolve, reject) => {
        init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        setTimeout(() => resolve(new Response(JSON.stringify({ semantic: true, results: [] }))), 90_000);
      }),
    );
    const answer = expect(new AxiomClient(context).searchCode("p", "q")).resolves.toMatchObject({ semantic: true });
    await vi.advanceTimersByTimeAsync(90_000);
    await answer;
    vi.useRealTimers();
  });

  it("surfaces the backend's error detail", async () => {
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail: "Project has not been analyzed yet" }), { status: 409 }));
    await expect(new AxiomClient(context).searchCode("p", "q")).rejects.toThrow("Project has not been analyzed yet");
  });

  it("maps hits to quick-pick rows and titles lexical results with the hint", () => {
    expect(searchItems({ results: [hit] })).toEqual([{ label: "charge_card", description: "src/pay.py:50", hit }]);
    expect(searchTitle({ semantic: true })).toBe("AXIOM search");
    expect(searchTitle({ semantic: false, hint: "run ollama pull m" })).toContain("run ollama pull m");
    expect(searchTitle({ semantic: false, hint: null })).toContain("no embedding model");
  });
});
