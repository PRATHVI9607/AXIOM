// patchcard.test.ts — the behaviour check of a patch is shown as passed, failed or skipped.
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { PatchOut } from "../api";
import PatchCard from "./PatchCard";

const base: PatchOut = { patch_id: "1", pattern: "sql_injection", confidence: 1, verified: false, original: "a", patched: "b" };
const card = (test_results?: PatchOut["test_results"]) =>
  renderToStaticMarkup(createElement(PatchCard, { patch: { ...base, test_results } }));

describe("patch behaviour check", () => {
  it.each(["passed", "failed", "skipped: no Landlock"])("shows %s", (result) => {
    expect(card({ property_check: result })).toContain(`Behaviour check: ${result}`);
  });

  it("says nothing when there was no check", () => {
    expect(card({ compiles: 1 })).not.toContain("Behaviour check");
    expect(card()).not.toContain("Behaviour check");
  });
});
