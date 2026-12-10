// dashboard.spec.ts — mocked-backend e2e: overview, error/retry, explorer, patches, live WS, 401 prompt.
import { expect, test } from "@playwright/test";
import { mockBackend } from "./mock";

test("overview renders health and top risks", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await expect(page.getByText("1.2.3")).toBeVisible();
  await expect(page.getByTestId("top-risk").first()).toContainText("process_payment");
  await expect(page.getByTestId("top-risk")).toHaveCount(5);
  await expect(page.getByTestId("top-risk").first()).toContainText("Input can reach a shell command");
  await expect(page.getByTestId("top-risk").first()).toContainText("Critical");
  await expect(page.getByRole("img", { name: /Health score 62/ })).toBeVisible();
  await expect(page.getByRole("img", { name: "Health 0.62, up 0.04 over 7 days" })).toBeVisible();
  await expect(page.getByText("▲", { exact: false }).first()).toBeVisible();
});

test("empty history shows the trend placeholder", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noHistory = true;
  await page.goto("/");
  await expect(page.getByText("Trend appears after the next analysis")).toBeVisible();
});

test("backend down shows error state and retry recovers", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.down = true;
  await page.goto("/");
  await expect(page.getByRole("alert").first()).toContainText(/Cannot reach/);
  mock.state.down = false;
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
});

test("graph explorer: load, search, select, blast radius, patches", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/graph");
  await expect(page.getByTestId("graph-summary")).toContainText("6 of 6 functions");
  await expect(page.getByTestId("graph-canvas")).toBeVisible();

  await page.getByPlaceholder("Search functions").fill("pay");
  await expect(page.getByTestId("graph-summary")).toContainText("1 of 6 functions");
  expect(mock.graphRequests.some((s) => s.includes("q=pay") && s.includes("page_size=2000"))).toBe(true);
  await page.getByPlaceholder("Search functions").fill("");
  await expect(page.getByTestId("graph-summary")).toContainText("6 of 6");

  await page.getByLabel("Include tests").check();
  await expect.poll(() => mock.graphRequests.some((s) => s.includes("include_tests=true"))).toBe(true);
  await page.getByLabel("Include tests").uncheck();

  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const panel = page.getByTestId("function-panel");
  await expect(panel).toContainText("/src/pay.py:10-40");
  await expect(panel.getByTestId("blast-entry")).toContainText("process_payment › handler");
  await expect(panel).toContainText("charge_card"); // callee

  await panel.getByRole("button", { name: "Generate patches" }).click();
  const patch = page.getByTestId("patch");
  await expect(patch).toContainText("verified");
  await expect(patch.getByText("+except Exception:")).toBeVisible();
  await expect(patch.getByText("-except:", { exact: true })).toBeVisible();
});

test("canvas click selects a node", async ({ page }) => {
  await mockBackend(page);
  await page.emulateMedia({ reducedMotion: "reduce" }); // layout settles synchronously
  await page.goto("/graph");
  const canvas = page.getByTestId("graph-canvas");
  await expect(canvas).toBeVisible();
  const box = await canvas.boundingBox();
  if (!box) throw new Error("no canvas box");
  // Scan a coarse grid for a hit: some point must land on a node of the 6-node graph.
  let selected = false;
  for (let gx = 0.3; gx <= 0.7 && !selected; gx += 0.04) {
    for (let gy = 0.3; gy <= 0.7 && !selected; gy += 0.04) {
      await page.mouse.click(box.x + box.width * gx, box.y + box.height * gy);
      selected = await page.getByTestId("function-panel").isVisible();
    }
  }
  expect(selected).toBe(true);
});

test("WS events drive progress, refresh and failure toast", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/graph");
  await expect(page.getByTestId("graph-summary")).toBeVisible();
  await expect(page.getByText("live: open")).toBeVisible();
  const before = mock.graphRequests.length;
  const ws = mock.ws();
  if (!ws) throw new Error("socket not connected");

  ws.send(JSON.stringify({ type: "analysis_started", job_id: "j", files: 4, full: false }));
  ws.send(JSON.stringify({ type: "analysis_progress", job_id: "j", stage: "embed", done: 2, total: 4 }));
  await expect(page.getByTestId("progress-label")).toContainText("embed 2/4");
  await expect(page.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");

  ws.send(JSON.stringify({ type: "health_update", job_id: "j", score: 0.7, functions: 6, edges: 5, elapsed_ms: 10, version: 3 }));
  await expect(page.getByTestId("progress-label")).toHaveCount(0);
  await expect.poll(() => mock.graphRequests.length).toBeGreaterThan(before);

  ws.send(JSON.stringify({ type: "analysis_failed", job_id: "j2", error: "parser crashed" }));
  await expect(page.getByRole("alert").filter({ hasText: "parser crashed" })).toBeVisible();
});

test("401 prompts for a token and retries with it", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.needAuth = true;
  await page.goto("/");
  const dialog = page.getByRole("dialog", { name: "API token required" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("API token").fill("tok-123");
  await dialog.getByRole("button", { name: "Save token" }).click();
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
  expect(mock.authHeaders).toContain("Bearer tok-123");
});
