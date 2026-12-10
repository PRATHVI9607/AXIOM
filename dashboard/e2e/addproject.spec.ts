// addproject.spec.ts — mocked e2e: first-run Add project form, no-graph empty state, stale stored project.
import { expect, test } from "@playwright/test";
import { mockBackend } from "./mock";

test("no projects: stale stored id is dropped and the form creates + scans", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noProjects = true;
  await page.goto("/");
  const form = page.getByRole("form", { name: "Add project" });
  await expect(form).toBeVisible();
  await form.getByLabel("Project name").fill("new");
  await form.getByLabel("Absolute folder path").fill("/src");
  await form.getByRole("button", { name: "Add and analyze" }).click();
  await expect.poll(() => mock.posts.length).toBe(2);
  expect(JSON.parse(mock.posts[0])).toEqual({ name: "new", root_path: "/src", languages: [] });
  expect(mock.posts[1]).toContain("project_id=");
});

test("API error from project creation is shown", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noProjects = true;
  mock.state.createError = "root_path is not under an allowed root";
  await page.goto("/graph");
  const form = page.getByRole("form", { name: "Add project" });
  await form.getByLabel("Project name").fill("x");
  await form.getByLabel("Absolute folder path").fill("/nope");
  await form.getByRole("button", { name: "Add and analyze" }).click();
  await expect(form.getByRole("alert")).toContainText("allowed root");
});

test("404 'No graph' shows the nothing-analyzed state, not Not found", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noGraph = true;
  for (const path of ["/", "/graph", "/security"]) {
    await page.goto(path);
    await expect(page.getByText("Nothing analyzed yet")).toBeVisible();
    await expect(page.getByText(/Not found/)).toHaveCount(0);
  }
});

test("Browse picker: navigate, select, defaults name; Esc closes; errors inline", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noProjects = true;
  await page.goto("/");
  const form = page.getByRole("form", { name: "Add project" });
  await form.getByRole("button", { name: "Browse…" }).click();
  const dlg = page.getByRole("dialog", { name: "Choose a folder" });
  await expect(dlg.getByLabel("Current folder")).toHaveText("/home/me");
  await page.keyboard.press("Escape");
  await expect(dlg).toHaveCount(0);
  await expect(form.getByRole("button", { name: "Browse…" })).toBeFocused();

  await form.getByRole("button", { name: "Browse…" }).click();
  await dlg.getByRole("button", { name: "code/" }).click();
  await dlg.getByRole("button", { name: "my-service/" }).click();
  await expect(dlg.getByText("No subfolders here.")).toBeVisible();
  await dlg.getByRole("button", { name: "Up" }).click();
  await expect(dlg.getByLabel("Current folder")).toHaveText("/home/me/code");
  await dlg.getByRole("button", { name: "my-service/" }).click();
  await dlg.getByRole("button", { name: "Select this folder" }).click();
  await expect(dlg).toHaveCount(0);
  await expect(form.getByLabel("Absolute folder path")).toHaveValue("/home/me/code/my-service");
  await expect(form.getByLabel("Project name")).toHaveValue("my-service");
});

test("Browse picker shows a 403 inline and keeps focus trapped", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noProjects = true;
  await page.goto("/");
  await page.getByRole("button", { name: "Browse…" }).click();
  const dlg = page.getByRole("dialog");
  for (let i = 0; i < 12; i++) await page.keyboard.press("Tab");
  await expect(dlg.locator(":focus")).toHaveCount(1); // focus never leaves the dialog
  await page.route(/\/api\/v1\/fs\/dirs/, (r) => r.fulfill({ status: 403, contentType: "application/json", body: JSON.stringify({ detail: "outside allowed roots" }) }));
  await dlg.getByRole("button", { name: "code/" }).click();
  await expect(dlg.getByRole("alert")).toContainText("outside allowed roots");
});
