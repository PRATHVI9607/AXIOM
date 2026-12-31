// keys.test.ts — unit tests for the global keyboard shortcuts.
import { describe, expect, it } from "vitest";
import { readKey } from "./keys";

const k = (key: string, mods: Partial<{ ctrlKey: boolean; metaKey: boolean; altKey: boolean }> = {}) => ({ key, ctrlKey: false, metaKey: false, altKey: false, ...mods });

describe("readKey", () => {
  it("navigates on g then a letter", () => {
    const first = readKey(false, k("g"), false);
    expect(first).toEqual({ action: null, pending: true });
    expect(readKey(first.pending, k("i"), false).action).toEqual({ type: "go", to: "/insights" });
    expect(readKey(first.pending, k("g"), false).action).toEqual({ type: "go", to: "/graph" });
    expect(readKey(false, k("i"), false).action).toBeNull();
  });

  it("ignores typing and modified keys", () => {
    expect(readKey(true, k("d"), true).action).toBeNull();
    expect(readKey(false, k("g", { ctrlKey: true }), false).pending).toBe(false);
    expect(readKey(false, k("?"), false).action).toEqual({ type: "help" });
    expect(readKey(false, k("Escape"), false).action).toEqual({ type: "close" });
  });
});
