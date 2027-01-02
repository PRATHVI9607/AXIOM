// insights.spec.ts — mocked-backend e2e for the Insights page: every tab, the 409 state, cycle cut highlighting, live refetch.
import { expect, test } from "@playwright/test";
import { mockBackend } from "./mock";

test("overview tiles", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  const tiles = page.getByTestId("overview-tiles");
  await expect(tiles).toContainText("Dead functions");
  await expect(tiles).toContainText("4");
  await expect(tiles).toContainText("src/ui.py");
});

test("dead code: confidence filter, groups, collapse, unused imports and dead files", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  await page.getByRole("tab", { name: "Dead code" }).click();
  await expect(page.getByTestId("explainer")).toContainText("appear unused");
  await expect(page.getByTestId("dead-group")).toHaveCount(2);
  await expect(page.getByText("render_page")).toHaveCount(0); // low hidden at default "medium"
  await page.getByRole("button", { name: "low", exact: true }).click();
  await expect(page.getByText("render_page")).toBeVisible();
  await page.getByRole("button", { name: "high", exact: true }).click();
  await expect(page.getByTestId("dead-group")).toHaveCount(1);
  await page.getByRole("button", { name: /src\/log\.py/ }).click();
  await expect(page.getByText("log_event")).toHaveCount(0);
  await page.getByRole("button", { name: /Unused imports/ }).click();
  await expect(page.getByRole("region", { name: "Unused imports" })).toContainText("src/io.py:1");
  await page.getByRole("button", { name: /Dead files/ }).click();
  await expect(page.getByText("src/legacy.py")).toBeVisible();
  await page.getByRole("button", { name: "Why?" }).last().click();
  await expect(page.getByText("nothing imports it")).toBeVisible();
  await expect(page.getByText("Suggested action").last()).toBeVisible();
});

test("cycles: largest first, suggestion highlighted with cut label", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  await page.getByRole("tab", { name: "Cycles" }).click();
  await expect(page.getByTestId("cycle-item").first()).toContainText("3 files");
  await expect(page.getByTestId("cut-suggestion")).toContainText("Move the shared helper");
  const cut = page.locator('[data-testid="cycle-edge"][data-cut="true"]');
  await expect(cut).toHaveCount(1);
  await expect(cut).toContainText("src/ui.py");
  await expect(cut).toContainText("cut here");
  await page.getByTestId("cycle-item").nth(1).click();
  await expect(page.getByText("No single call breaks")).toBeVisible();
});

test("hotspots sort", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  await page.getByRole("tab", { name: "Hotspots" }).click();
  await expect(page.getByTestId("hotspot-row").first()).toContainText("process_payment");
  await page.getByRole("button", { name: "Risk", exact: true }).click();
  await page.getByRole("button", { name: "Risk", exact: true }).click(); // ascending
  await expect(page.getByTestId("hotspot-row").first()).toContainText("handler");
});

test("modules: canvas matrix and table fallback", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  await page.getByRole("tab", { name: "Modules" }).click();
  await expect(page.getByTestId("module-matrix")).toBeVisible();
  await page.getByRole("button", { name: "Show as table" }).click();
  await expect(page.getByRole("table", { name: "File dependencies" })).toContainText("src/api.py");
  await expect(page.getByRole("table", { name: "File dependencies" })).toContainText("src/pay.py (1)");
});

test("duplicates: pick two members, diff shown", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  await page.getByRole("tab", { name: "Duplicates" }).click();
  await expect(page.getByTestId("clone-group")).toHaveCount(1);
  await page.getByRole("checkbox").nth(0).check();
  await page.getByRole("checkbox").nth(1).check();
  await expect(page.getByLabel("Patch diff")).toContainText("+        s += i * 2");
});

test("409 shows the analyze-first state", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noGraph = true;
  await page.goto("/insights");
  await expect(page.getByText("Analyze the project first")).toBeVisible();
});

test("refetches on health_update", async ({ page }) => {
  const mock = await mockBackend(page);
  let calls = 0;
  await page.route(/\/insights\/[^/]+$/, (r) => (calls++, r.fallback()));
  await page.goto("/insights");
  await expect(page.getByTestId("overview-tiles")).toBeVisible();
  const before = calls;
  await expect.poll(() => mock.ws() !== null).toBe(true);
  mock.ws()?.send(JSON.stringify({ type: "health_update", version: 2, score: 0.6, functions: 6, edges: 5 }));
  await expect.poll(() => calls).toBeGreaterThan(before);
});

test("tab deep link and explainers", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights?tab=cycles");
  await expect(page.getByRole("tab", { name: "Cycles" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("explainer")).toContainText("call each other in a circle");
  for (const name of ["Hotspots", "Modules", "Duplicates"]) {
    await page.getByRole("tab", { name }).click();
    await expect(page.getByTestId("explainer")).toBeVisible();
  }
});

test("hotspot Why? shows reason and action", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights?tab=hotspots");
  await page.getByRole("button", { name: "Why?" }).first().click();
  await expect(page.getByText("Reason")).toBeVisible();
  await expect(page.getByText("Suggested action")).toBeVisible();
});

test("mobile: the confidence info button stays beside the filter buttons", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockBackend(page);
  await page.goto("/insights?tab=dead");
  const high = await page.getByRole("button", { name: "high", exact: true }).boundingBox();
  const info = await page.getByRole("button", { name: "About confidence" }).boundingBox();
  expect(Math.abs((high?.y ?? 0) - (info?.y ?? 99))).toBeLessThan(12);
});
