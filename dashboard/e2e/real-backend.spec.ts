// real-backend.spec.ts — optional smoke test against a running backend; set AXIOM_E2E_BASE_URL (e.g. http://localhost:8000).
import { expect, test } from "@playwright/test";

const base = process.env.AXIOM_E2E_BASE_URL;
test.skip(!base, "AXIOM_E2E_BASE_URL not set");

test("real backend /health answers and the shell loads", async ({ page, request }) => {
  const res = await request.get(`${base}/health`);
  expect(res.ok()).toBe(true);
  await page.route(/\/(api\/v1\/|health|ready)/, (route) => {
    const u = new URL(route.request().url());
    if (u.pathname.startsWith("/src")) return route.fallback();
    return route.continue({ url: `${base}${u.pathname}${u.search}` });
  });
  await page.goto("/");
  await expect(page.getByText("backend online")).toBeVisible();
});
