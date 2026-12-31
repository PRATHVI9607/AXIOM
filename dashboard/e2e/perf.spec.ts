// perf.spec.ts — the graph explorer stays responsive on a big project (500 nodes, the server's cap).
import { expect, test } from "@playwright/test";
import { mockBackend, PID } from "./mock";

const N = 500;
const nodes = Array.from({ length: N }, (_, i) => ({ id: `n${i}`, label: `fn_${i}`, risk_score: (i % 10) / 10, language: "python", file_path: `/src/m${i % 40}.py`, start_line: 1, end_line: 20 }));
const edges = Array.from({ length: N * 2 }, (_, i) => ({ source: `n${i % N}`, target: `n${(i * 7 + 1) % N}`, type: "CALLS", weight: 1, confidence: i % 5 === 0 ? "guess" : "exact" }));

for (const motion of ["no-preference", "reduce"] as const) {
  test(`no long task over 200 ms while laying out 500 nodes (motion: ${motion})`, async ({ page }) => {
    await mockBackend(page);
    await page.route(new RegExp(`/graph/${PID}/subgraph`), (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ nodes, edges, total_nodes: 9000, page: 1 }) }));
    await page.emulateMedia({ reducedMotion: motion });
    await page.addInitScript(() => {
      const w = window as unknown as { longest: number };
      w.longest = 0;
      new PerformanceObserver((l) => l.getEntries().forEach((e) => (w.longest = Math.max(w.longest, e.duration)))).observe({ type: "longtask", buffered: true });
    });
    await page.goto("/graph");
    await expect(page.getByTestId("graph-summary")).toContainText("500 of 9,000 functions");
    await expect(page.locator('[data-layout="done"]')).toBeVisible({ timeout: 25_000 });
    expect(await page.evaluate(() => (window as unknown as { longest: number }).longest)).toBeLessThan(200);
  });
}
