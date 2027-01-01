// auth.spec.ts — sign-in with auth on: password check, the token prompt, expired and foreign credentials.
import { expect, test } from "@playwright/test";
import { API, bearer, expiredToken, OTHER, PASSWORD, ROOT, state } from "./env";

test("a wrong password is refused without saying which part was wrong", async ({ request }) => {
  for (const email of ["owner@example.com", "nobody@example.com"]) {
    const res = await request.post(`${API}/auth/local`, { data: { email, password: `${PASSWORD}x` } });
    expect(res.status()).toBe(401);
    expect(await res.json()).toEqual({ detail: "Invalid email or password" });
  }
});

test("signing in: prompt, rejected token, then a real token shows the project", async ({ page }) => {
  await page.goto("/");
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("API token").fill("not-a-token");
  await dialog.getByRole("button", { name: "Save token" }).click();
  await expect(dialog).toBeVisible();

  await dialog.getByLabel("API token").fill(state().token);
  await dialog.getByRole("button", { name: "Save token" }).click();
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
  await expect(page.getByText("Live: open")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("an expired token brings the prompt back", async ({ page, request }) => {
  const token = expiredToken();
  expect((await request.get(`${API}/projects`, { headers: bearer(token) })).status()).toBe(401);
  await page.addInitScript((t) => sessionStorage.setItem("axiom_token", t), token);
  await page.goto("/");
  await expect(page.getByRole("dialog")).toContainText("API token required");
  await expect(page.getByTestId("top-risk")).toHaveCount(0);
});

test("another user's project is a 404 and is never shown", async ({ page, request }) => {
  const { foreignPid, pid } = state();
  for (const path of [`/projects/${foreignPid}`, `/graph/${foreignPid}`, `/insights/${foreignPid}`, `/search/${foreignPid}?q=hidden`])
    expect((await request.get(`${API}${path}`, { headers: bearer() })).status(), path).toBe(404);
  await page.addInitScript((t) => sessionStorage.setItem("axiom_token", t), state().token);
  await page.goto(`/graph?project=${foreignPid}`);
  await expect(page).toHaveURL(new RegExp(`project=${pid}`));
  await expect(page.getByText("hidden", { exact: true })).toHaveCount(0);
});

test("paths outside the project or the allowed roots are rejected", async ({ page, request }) => {
  const { pid } = state();
  for (const file_path of ["../other/secret.py", `${OTHER}/secret.py`, "/etc/passwd"]) {
    const res = await request.post(`${API}/patches/${pid}/generate`, { headers: bearer(), data: { file_path } });
    expect(res.status(), file_path).toBe(400);
  }
  const outside = await request.post(`${API}/projects`, { headers: bearer(), data: { name: "x", root_path: `${ROOT}/../../..`, languages: [] } });
  expect(outside.status()).toBe(400);
  const dirs = await request.get(`${API}/fs/dirs?path=/etc`, { headers: bearer() });
  expect(dirs.ok(), "listing /etc").toBe(false);

  await page.addInitScript((t) => sessionStorage.setItem("axiom_token", t), state().token);
  await page.goto("/settings");
  const form = page.getByRole("form", { name: "Add project" });
  await form.getByLabel("Project name").fill("escape");
  await form.getByLabel("Absolute folder path").fill("/etc");
  await form.getByRole("button", { name: "Add and analyze" }).click();
  await expect(form.getByRole("alert")).toContainText("outside the allowed roots");
});

test("the sign-in page: wrong password, then the right one, with live updates", async ({ page }) => {
  await page.addInitScript((pid) => localStorage.setItem("axiom_project", pid), state().pid);
  await page.goto("/");
  await page.getByRole("dialog").getByRole("link", { name: "Sign in with a password" }).click();
  const form = page.getByRole("form", { name: "Sign in" });
  await form.getByLabel("Email").fill("owner@example.com");
  await form.getByLabel("Password").fill(`${PASSWORD}x`);
  await form.getByRole("button", { name: "Sign in" }).click();
  await expect(form.getByRole("alert")).toHaveText("Invalid email or password");
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await form.getByLabel("Password").fill(PASSWORD);
  await form.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
  await expect(page.getByText("Live: open")).toBeVisible(); // the socket refused before sign-in reconnects
  await expect(page.getByRole("dialog")).toHaveCount(0);
});
