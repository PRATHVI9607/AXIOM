// api.test.ts — unit tests for API error mapping, 401 notification and detail normalization.
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, authEvents, describeError, normalizeDetail, request } from "./api";

afterEach(() => vi.unstubAllGlobals());

function stubFetch(res: Response | Error) {
  vi.stubGlobal("sessionStorage", { getItem: () => null });
  vi.stubGlobal("fetch", vi.fn(() => (res instanceof Error ? Promise.reject(res) : Promise.resolve(res))));
}

describe("describeError", () => {
  it("maps statuses to messages", () => {
    expect(describeError(new ApiError("x", 401))).toMatch(/Authentication/);
    expect(describeError(new ApiError("x", 409))).toMatch(/analysis/);
    expect(describeError(new ApiError("boom", 500))).toBe("Backend error 500: boom");
    expect(describeError(new ApiError("offline", 0))).toBe("offline");
    expect(describeError(new Error("plain"))).toBe("plain");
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
