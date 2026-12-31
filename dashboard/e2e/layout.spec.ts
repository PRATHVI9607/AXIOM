// layout.spec.ts — shell behaviour: sidebar collapse, mobile drawer, keyboard tooltips, project switcher, skip link, security page.
import { expect, test } from "@playwright/test";
import { mockBackend } from "./mock";

test("sidebar nav marks the active page and collapses to a rail that persists", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/insights");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav.getByRole("link", { name: "Insights" })).toHaveAttribute("aria-current", "page");
  const side = page.locator("#sidebar");
  expect((await side.boundingBox())?.width).toBe(240);
  await page.getByRole("button", { name: "Collapse sidebar" }).click();
  await expect.poll(async () => (await side.boundingBox())?.width).toBe(64);
  await page.reload();
  expect((await side.boundingBox())?.width).toBe(64);
  await expect(nav.getByRole("link", { name: "Security" })).toBeVisible();
  await page.getByRole("button", { name: "Expand sidebar" }).click();
  await expect.poll(async () => (await side.boundingBox())?.width).toBe(240);
});

test("mobile: sidebar becomes a top drawer", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockBackend(page);
  await page.goto("/");
  await expect(page.locator("#sidebar")).toBeHidden();
  await page.getByRole("button", { name: "Menu" }).click();
  await expect(page.locator("#sidebar")).toBeVisible();
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Graph" }).click();
  await expect(page).toHaveURL(/\/graph(\?|$)/);
  await expect(page.locator("#sidebar")).toBeHidden();
});

test("info tooltips open with the keyboard and close with Escape", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  const tip = page.getByRole("button", { name: "About Health" });
  await tip.focus();
  await page.keyboard.press("Enter");
  await expect(tip).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByRole("tooltip")).toContainText("Above 0.9 is healthy; below 0.7 needs attention");
  await page.keyboard.press("Escape");
  await expect(page.getByRole("tooltip")).toHaveCount(0);
});

test("project switcher lists projects and switches", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Switch project" }).click();
  await expect(page.getByRole("option")).toHaveCount(2);
  await page.getByRole("option", { name: /billing-api/ }).click();
  expect(await page.evaluate(() => localStorage.getItem("axiom_project"))).toBe("proj-other");
  await expect(page.getByRole("button", { name: "Switch project" })).toContainText("billing-api");
});

test("a second project can be added from the switcher", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Switch project" }).click();
  await page.getByRole("link", { name: "+ Add project" }).click();
  await expect(page).toHaveURL(/\/settings(\?|$)/);
  await expect(page.getByRole("form", { name: "Add project" })).toBeVisible();
  await expect(page.getByRole("button", { name: /browse/i })).toBeVisible();
});

test("skip link moves focus to main content", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
});

test("security page: scan a file, see what it fixes and the verified diff", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/security");
  await expect(page.getByTestId("security-file").first()).toContainText("/src/pay.py");
  const findings = page.getByTestId("security-file").first().getByTestId("file-findings");
  await expect(findings).toContainText("shell_injection");  // shown before any scan
  await expect(findings).toContainText("top finding: process_payment, risk 0.91");
  await page.getByTestId("security-file").first().getByRole("button", { name: "Scan for fixes" }).click();
  const patch = page.getByTestId("patch").first();
  await expect(patch).toContainText("verified");
  await expect(patch).toContainText("What this fixes");
  await expect(patch.getByText("+except Exception:")).toBeVisible();
});

test("overview insight rows link to the matching tab", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await page.getByRole("link", { name: /Call cycles/ }).click();
  await expect(page).toHaveURL(/tab=cycles/);
  await expect(page.getByRole("tab", { name: "Cycles" })).toHaveAttribute("aria-selected", "true");
});
