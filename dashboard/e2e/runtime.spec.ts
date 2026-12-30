// runtime.spec.ts — eBPF runtime data in the function panel and the tracer card, against the mock.
import { expect, test } from "@playwright/test";
import { mockBackend } from "./mock";

test("function panel shows runtime data only when the function has it", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.runtime = "on";
  await page.goto("/graph");
  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const panel = page.getByTestId("function-panel");
  const runtime = panel.getByRole("region", { name: "Runtime" });
  await expect(runtime).toContainText("42");
  await expect(runtime).toContainText("/etc/payment.conf");
  await panel.getByRole("button", { name: "charge_card" }).first().click();
  await expect(panel.getByRole("heading", { name: "charge_card" })).toBeVisible();
  await expect(panel.getByRole("region", { name: "Runtime" })).toHaveCount(0);
});

test("settings tells how to start the tracer, then shows it connected", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/settings");
  await expect(page.getByText("Tracer not running")).toBeVisible();
  await expect(page.getByText("axiom trace")).toBeVisible();
  mock.state.runtime = "on";
  await page.getByRole("button", { name: "Check again" }).click();
  await expect(page.getByText("Tracer connected")).toBeVisible();
  await expect(page.getByText("1 function has runtime data.")).toBeVisible();
});

test("settings reports a failed tracer status request", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.runtime = "error";
  await page.goto("/settings");
  await expect(page.getByRole("alert").filter({ hasText: "Backend error 500" })).toBeVisible();
});
