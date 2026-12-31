// queryCache.test.ts — unit tests for the page cache.
import { describe, expect, it } from "vitest";
import { clearCache, readCache, writeCache } from "./queryCache";

describe("queryCache", () => {
  it("evicts the least recently used page", () => {
    clearCache();
    for (let i = 0; i < 100; i++) writeCache(`k${i}`, i);
    expect(readCache("k0")).toBe(0); // now the most recent
    writeCache("k100", 100);
    expect(readCache("k1")).toBeUndefined();
    expect(readCache("k0")).toBe(0);
    clearCache();
    expect(readCache("k0")).toBeUndefined();
  });
});
