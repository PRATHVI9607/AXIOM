// freshness.test.ts — a page is behind only when something it loaded is older than the server's version.
import { describe, expect, it } from "vitest";
import { noteLoaded, takeStale } from "./freshness";

describe("freshness", () => {
  it("is not stale with nothing loaded, or with the server's own version", () => {
    expect(takeStale("a", 3)).toBe(false);
    noteLoaded("a", 3);
    expect(takeStale("a", 3)).toBe(false);
  });
  it("keeps the oldest of several replies, once, per project", () => {
    noteLoaded("b", 4);
    noteLoaded("b", 2);
    noteLoaded("b", 4);
    expect(takeStale("c", 3)).toBe(false);
    expect(takeStale("b", 3)).toBe(true);
    expect(takeStale("b", 3)).toBe(false);
  });
});
