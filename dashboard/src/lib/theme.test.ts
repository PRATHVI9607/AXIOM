// theme.test.ts — the theme follows the system unless the user chose one.
import { describe, expect, it } from "vitest";
import { resolve } from "./theme";

describe("resolve", () => {
  it("follows the system only without a choice", () => {
    expect(resolve("system", true)).toBe("light");
    expect(resolve("system", false)).toBe("dark");
    expect(resolve("light", false)).toBe("light");
    expect(resolve("dark", true)).toBe("dark");
  });
});
