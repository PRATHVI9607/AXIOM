// cuts.test.ts — the non-minimal cycle flag reaches the cycles view.
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { normalizeCycles } from "../api";
import { CutsNote } from "./CutsNote";

const note = (raw: Record<string, unknown>) => {
  const [c] = normalizeCycles([{ nodes: ["a", "b"], ...raw }]);
  return renderToStaticMarkup(createElement(CutsNote, { minimal: c.minimal }));
};

describe("non-minimal cycle cuts", () => {
  it("are flagged only when the backend says so", () => {
    expect(note({ minimal: false })).toContain("too large to minimise");
    expect(note({})).toBe("");
  });
});
