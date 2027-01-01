// insights.spec.ts — dead code bands, cycles and clones from a real analysis.
import { expect, test } from "@playwright/test";
import { getJson, signIn, state } from "./env";

test.beforeEach(({ page }) => signIn(page));

test("cycle with its cut edge", async ({ page }) => {
  await page.goto("/insights?tab=cycles");
  const cycle = page.getByTestId("cycle-item").filter({ hasText: "cycle3" });
  await cycle.click();
  await expect(page.getByTestId("cycle-edge")).toHaveCount(3);
  await expect(page.locator('[data-testid="cycle-edge"][data-cut="true"]').first()).toContainText("cut here");
  await expect(page.getByTestId("cut-suggestion").first()).toContainText("cycle3");
});

test("dead code bands match the API", async ({ page, request }) => {
  type Dead = { functions: { name: string }[]; total: { functions: number } };
  const band = (c: string) => getJson<Dead>(request, `/insights/${state().pid}/deadcode?min_confidence=${c}&limit=200`);
  const [high, medium, low] = await Promise.all([band("high"), band("medium"), band("low")]);
  expect(high.total.functions).toBeGreaterThan(0);
  expect(low.total.functions).toBeGreaterThanOrEqual(medium.total.functions);
  expect(medium.total.functions).toBeGreaterThanOrEqual(high.total.functions);

  for (const [c, data] of [["high", high], ["medium", medium], ["low", low]] as const) {
    await page.goto(`/insights?tab=dead&conf=${c}&size=100`);
    await expect(page.getByRole("heading", { name: `Dead functions (${data.total.functions})` })).toBeVisible();
    await expect(page.getByTestId("dead-group").first()).toBeVisible();
  }
});

test("duplicate groups", async ({ page }) => {
  await page.goto("/insights?tab=duplicates&q=clones");
  const group = page.getByTestId("clone-group").filter({ hasText: "renamed.py" });
  await expect(group).toContainText("orig.py");
  await expect(group).toContainText("renamed.py");
});
