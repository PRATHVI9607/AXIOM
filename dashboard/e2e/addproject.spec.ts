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
