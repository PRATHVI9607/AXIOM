// python.spec.ts — guards the e2e harness: which Python starts the real backend, and the failure when none can.
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import { candidates, findPython } from "./python";

const repo = resolve(import.meta.dirname, "../..");

test("an explicit choice is the only candidate", () => {
  expect(candidates(repo, { AXIOM_E2E_PYTHON: "/x/python", PATH: "" })).toEqual(["/x/python"]);
});

test("the interpreter found is reported by its own path, skipping ones that cannot run the backend", () => {
  const good = process.env.AXIOM_E2E_PYTHON as string;
  expect(findPython(repo, ["/nonexistent/python", good])).toBe(good);
});

test("no usable interpreter is a clear error", () => {
  expect(() => findPython(repo, ["/nonexistent/python", "false"])).toThrow(/No Python can run.*AXIOM_E2E_PYTHON/s);
});
