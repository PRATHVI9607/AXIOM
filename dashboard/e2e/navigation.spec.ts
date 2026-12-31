// navigation.spec.ts — server paging, deep links, keyboard shortcuts, breadcrumbs and jumping between views.
import { expect, test } from "@playwright/test";
import { mockBackend, PID } from "./mock";

test("pagination asks the server for one page and remembers it in the URL", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.many = 120;
  await page.goto("/insights?tab=hotspots");
  await expect(page.getByTestId("hotspot-row")).toHaveCount(25);
  await expect(page.getByTestId("page-range")).toHaveText("1-25 of 120");
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByTestId("page-range")).toHaveText("26-50 of 120");
  await expect(page.getByTestId("hotspot-row").first()).toContainText("hot_25");
  await expect(page).toHaveURL(/page=2/);
  expect(mock.requests.some((r) => r.includes("/hotspots?") && r.includes("limit=25") && r.includes("offset=25"))).toBe(true);
  await page.getByLabel("Per page").selectOption("50");
  await expect(page.getByTestId("page-range")).toHaveText("1-50 of 120");
  await page.goto("/insights?tab=hotspots&page=99"); // past the end: clamps to the last page
  await expect(page.getByTestId("page-range")).toHaveText("101-120 of 120");
});

test("a deep link restores tab, filters, page and the open function", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.many = 120;
  await page.goto("/insights?tab=hotspots&page=3&sort=fan_in&order=asc&q=hot&fn=f1");
  await expect(page.getByRole("tab", { name: "Hotspots" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByTestId("page-range")).toHaveText("51-75 of 120");
  await expect(page.getByRole("searchbox", { name: "Filter by name or path" })).toHaveValue("hot");
  await expect(page.getByTestId("function-panel")).toContainText("process_payment");
  await expect(page).toHaveURL(new RegExp(`project=${PID}`));
  const url = page.url();
  await page.reload();
  await expect(page.getByTestId("page-range")).toHaveText("51-75 of 120");
  await expect(page.getByTestId("function-panel")).toContainText("process_payment");
  expect(page.url()).toBe(url);
  const crumbs = page.getByRole("navigation", { name: "Breadcrumb" });
  await expect(crumbs).toContainText("demo/Insights/process_payment");
});

test("keyboard shortcuts navigate, show help, and Esc closes", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
  await page.keyboard.press("g");
  await page.keyboard.press("i");
  await expect(page).toHaveURL(/\/insights/);
  await page.keyboard.press("g");
  await page.keyboard.press("g");
  await expect(page).toHaveURL(/\/graph/);
  await page.getByPlaceholder("Search functions").pressSequentially("gs"); // typing never navigates
  await expect(page).toHaveURL(/\/graph/);
  await page.getByPlaceholder("Search functions").fill("");
  await page.getByRole("heading", { name: "Graph" }).click();
  await page.keyboard.press("?");
  const help = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(help).toBeVisible();
  const url = page.url();
  await page.keyboard.press("g");
  await page.keyboard.press("i");
  await expect(help).toBeVisible();
  expect(page.url()).toBe(url); // the open dialog owns the keys
  await page.keyboard.press("Escape");
  await expect(help).toBeHidden();
  await page.keyboard.press("g");
  await page.keyboard.press("d");
  await page.getByTestId("top-risk").first().click();
  await expect(page.getByTestId("function-panel")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("function-panel")).toHaveCount(0);
});

test("from a finding to the panel, its callees and the same item in the graph", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/security");
  await page.getByRole("button", { name: "process_payment" }).click();
  const panel = page.getByTestId("function-panel");
  await panel.getByRole("button", { name: "charge_card" }).first().click();
  await expect(panel.getByRole("heading", { name: "charge_card" })).toBeVisible();
  await page.getByRole("link", { name: "Show in graph" }).click();
  await expect(page).toHaveURL(/\/graph\?.*fn=f2/);
  await expect(page.getByTestId("graph-canvas")).toBeVisible();
  await expect.poll(() => mock.graphRequests.some((r) => r.includes("focus=f2"))).toBe(true);
});

test("tabs move with the arrow keys", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/insights");
  await page.getByRole("tab", { name: "Overview" }).focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("tab", { name: "Dead code" })).toBeFocused();
  await expect(page).toHaveURL(/tab=dead/);
  // two presses with no render in between, as with a fast key repeat
  await page.evaluate(() => {
    for (let i = 0; i < 2; i++) document.activeElement?.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }));
  });
  await expect(page).toHaveURL(/tab=hotspots/);
  // changing the URL must not reload app-level data
  expect(mock.requests.filter((r) => r === "/api/v1/projects").length).toBeLessThanOrEqual(2); // the first load, plus adopting the project
});

test("the search box follows the URL (regression: it re-applied the old text)", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/graph");
  const box = page.getByPlaceholder("Search functions");
  await box.fill("pay");
  await expect(page).toHaveURL(/q=pay/);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Graph" }).click();
  await expect(box).toHaveValue("");
  await page.waitForTimeout(400);
  await expect(page).not.toHaveURL(/q=pay/);
});

test("the overview needs one data request and hovering a nav link fetches its page", async ({ page }) => {
  const mock = await mockBackend(page);
  const scripts: string[] = [];
  page.on("request", (r) => r.resourceType() === "script" && scripts.push(r.url()));
  await page.goto("/");
  await expect(page.getByTestId("top-risk")).toHaveCount(5);
  await expect(page.getByRole("link", { name: /Call cycles/ })).toContainText("2");
  const data = mock.requests.filter((r) => /\/(graph|insights)\//.test(r));
  expect(data).toEqual([`/api/v1/graph/${PID}/overview`]);
  expect(scripts.some((s) => s.includes("Security"))).toBe(false);
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Security" }).hover();
  await expect.poll(() => scripts.some((s) => s.includes("Security"))).toBe(true);
});
