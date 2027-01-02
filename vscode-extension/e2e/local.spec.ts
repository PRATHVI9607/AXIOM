// local.spec.ts — one user's session with a backend the extension starts and stops itself.
import { rmSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { freePort, isUp, PYTHON, Window } from "./window";

test.describe.configure({ mode: "serial" });

let w: Window;
let url: string;
let dashboard: { url: string; stop: () => void };

test.beforeAll(async () => {
  url = `http://127.0.0.1:${await freePort()}`;
  const site = createServer((_q, r) => r.end("ok"));
  await new Promise<void>((up) => site.listen(0, "127.0.0.1", up));
  dashboard = { url: `http://127.0.0.1:${(site.address() as AddressInfo).port}`, stop: () => void site.close() };
  w = await Window.open(Window.prepare(), { "axiom.serverUrl": url, "axiom.pythonPath": PYTHON(), "axiom.dashboardUrl": dashboard.url, "axiom.testCommand": `${PYTHON()} -m pytest -q` });
});
test.afterEach(async ({}, info) => w.picture(info));
test.afterAll(async () => {
  await w?.remove();
  dashboard?.stop();
});

test("says it is offline and starts nothing before it is asked to", async () => {
  await expect(w.status).toContainText("AXIOM: offline");
  expect(await isUp(url)).toBe(false);
});

test("Scan workspace starts the backend and ranks the functions by risk", async () => {
  const view = await w.sidebar();
  await view.locator("#scan").click();
  const rows = view.locator("li");
  await expect(rows.first()).toContainText("find", { timeout: 60_000 });
  await expect(rows.first()).toContainText("db.py:4");
  await expect(view.locator("li .fn", { hasText: /^(net|gross|invoice|legacy|_forgotten)$/ })).toHaveCount(5);
  expect(await isUp(url)).toBe(true);
  await expect(w.status).toContainText(/\d/);
  await expect(w.status).not.toContainText("offline");
});

test("a row opens the function; its risk is a problem and a hover", async () => {
  const view = await w.sidebar();
  await view.locator("li", { hasText: "find" }).first().click();
  await w.at("pkg/db.py", 4);
  const problems = await w.problems();
  await expect(problems).toHaveCount(1);
  await expect(problems).toContainText("find");
  await w.page.locator(".monaco-editor .view-line", { hasText: "def find" }).getByText("find").hover();
  await expect(w.page.locator(".monaco-hover", { hasText: "Risk score:" })).toBeVisible();
});

test("blast radius lists the callers and opens the chosen one", async () => {
  await w.goto("pkg/prices.py", 2);
  await w.command("AXIOM: Show Blast Radius for Function");
  await expect(w.page.locator(".quick-input-title")).toHaveText("Blast radius of net");
  await expect(w.rows.filter({ hasText: "gross" }).first()).toBeVisible();
  await w.rows.filter({ hasText: /^invoice/ }).first().click();
  await w.at("pkg/prices.py", 9);
});

test("breaking a function shows what really fails and leaves the files alone", async () => {
  const before = w.read("pkg/prices.py");
  await w.goto("pkg/prices.py", 2);
  await w.command("AXIOM: Break This Function");
  await expect(w.page.locator(".quick-input-title")).toContainText("broke with net, 1 of 1 tests failed", { timeout: 60_000 });
  await expect(w.page.getByRole("option", { name: /gross, breaks \(seen\)/ })).toBeVisible();
  expect(w.read("pkg/prices.py")).toBe(before);
  await w.page.getByRole("option", { name: /invoice, breaks \(seen\)/ }).click();
  await w.at("pkg/prices.py", 9);
});

test("a function nothing calls fades", async () => {
  await w.goto("pkg/prices.py", 13);
  await expect(w.page.locator(".monaco-editor .squiggly-inline-unnecessary").first()).toBeVisible();
});

test("saving a file updates its problems, both ways", async () => {
  const problems = await w.problems();
  await w.goto("pkg/prices.py", 14);
  await w.page.keyboard.press("Control+End");
  // typed as a user would, except that the editor must not add its own indentation or quotes
  const added = '\n\ndef run(cmd):\n    import os\n    return os.system("ls " + cmd)\n';
  await w.app.evaluate(({ clipboard }, text) => clipboard.writeText(text), added);
  await w.page.keyboard.press("Control+V");
  await w.page.keyboard.press("Control+S");
  await expect(problems.filter({ hasText: "run" })).toHaveCount(1);
  // the side bar shows the same state as the editor and the status bar
  const view = await w.sidebar();
  await expect(view.locator("li", { hasText: "run" })).toHaveCount(1);
  await expect(view.locator(".chip", { hasText: "high" })).toContainText("2");
  await w.goto("pkg/prices.py", 14);
  await w.page.keyboard.press("Control+Z");
  await w.page.keyboard.press("Control+S");
  await expect(problems.filter({ hasText: "run" })).toHaveCount(0);
  await expect(view.locator("li", { hasText: "run" })).toHaveCount(0);
  await expect(view.locator(".chip", { hasText: "high" })).toContainText("1");
  expect(w.read("pkg/prices.py")).not.toContain("os.system");
});

test("a fix is shown as a diff and changes the file only after Apply", async () => {
  await w.goto("pkg/db.py", 5);
  const before = w.read("pkg/db.py");
  await w.command("AXIOM: Fix this function");
  const dialog = w.page.locator(".monaco-dialog-box", { hasText: "Apply the AXIOM fix" });
  await expect(dialog).toBeVisible();
  await expect(w.page.locator(".monaco-diff-editor")).toBeVisible();
  expect(w.read("pkg/db.py")).toBe(before);
  await dialog.getByRole("button", { name: "Apply" }).click();
  await w.goto("pkg/db.py", 5);
  await w.page.keyboard.press("Control+S");
  // the answer comes when the file is no longer in front: its problem must still go away
  await w.goto("pkg/prices.py", 1);
  await expect.poll(() => w.read("pkg/db.py")).toMatch(/execute\(.*\?.*,\s*[([]name/s);
  await expect(await w.problems()).toHaveCount(0);
});

test("tests for the current changes are the ones that reach them", async () => {
  await w.command("AXIOM: Tests for Current Changes");
  await expect(w.page.locator(".quick-input-title")).toContainText("Tests affected by current changes (safe mode)");
  await expect(w.rows.filter({ hasText: "test_find" })).toHaveCount(1);
  await expect(w.rows.filter({ hasText: "test_invoice" })).toHaveCount(0);
  await w.rows.filter({ hasText: "Copy as pytest command" }).click();
  await expect(w.toast("pytest command copied")).toBeVisible();
  expect(await w.app.evaluate(({ clipboard }) => clipboard.readText())).toContain("tests/test_db.py::test_find");
});

test("code search finds a function and opens it", async () => {
  await w.command("AXIOM: Search Code");
  await w.input.fill("invoice");
  await w.input.press("Enter");
  await w.rows.filter({ hasText: /^invoice/ }).first().click();
  await w.at("pkg/prices.py", 9);
});

test("a deleted file leaves the results", async () => {
  const view = await w.sidebar();
  await expect(view.locator("li", { hasText: "legacy" })).toHaveCount(1);
  rmSync(join(w.root, "pkg/old.py"));
  await expect(view.locator("li", { hasText: "legacy" })).toHaveCount(0);
});

test("the dashboard opens in the browser, or the message says how to start it", async () => {
  await w.command("AXIOM: Open Dashboard");
  await expect.poll(() => w.opened().map((u) => u.replace(/\/$/, ""))).toEqual([dashboard.url]);
  dashboard.stop();
  await w.command("AXIOM: Show Insights");
  await expect(w.toast("the dashboard is not running")).toBeVisible();
  expect(w.opened()).toHaveLength(1);
});

test("closing the window stops the backend it started", async () => {
  await w.close();
  await expect.poll(() => isUp(url), { timeout: 15_000 }).toBe(false);
});

test("the next window finds the project and its results again", async () => {
  w = await Window.open(w.tmp, { "axiom.serverUrl": url, "axiom.pythonPath": PYTHON(), "axiom.dashboardUrl": dashboard.url });
  await expect(w.status).toContainText("AXIOM: offline");
  await w.goto("pkg/prices.py", 2);
  await w.command("AXIOM: Analyze Current File");
  await expect.poll(() => isUp(url), { timeout: 40_000 }).toBe(true);
  await expect(async () => {
    await w.command("AXIOM: Show Blast Radius for Function");
    await expect(w.page.locator(".quick-input-title")).toHaveText("Blast radius of net", { timeout: 3_000 });
  }).toPass();
});
