// perf.spec.ts — the graph explorer's work on a big project (500 nodes, the server's cap) stays bounded.
// Counts, not milliseconds: requests, DOM nodes and canvas redraws, so a busy machine cannot fail it.
import { expect, test } from "@playwright/test";
import { mockBackend, PID } from "./mock";

const N = 500;
const nodes = Array.from({ length: N }, (_, i) => ({ id: `n${i}`, label: `fn_${i}`, risk_score: (i % 10) / 10, language: "python", file_path: `/src/m${i % 40}.py`, start_line: 1, end_line: 20 }));
const edges = Array.from({ length: N * 2 }, (_, i) => ({ source: `n${i % N}`, target: `n${(i * 7 + 1) % N}`, type: "CALLS", weight: 1, confidence: i % 5 === 0 ? "guess" : "exact" }));
/** The simulation cools by 0.985 a tick down to 0.02, so no layout has more ticks than this. */
const TICKS = Math.ceil(Math.log(0.02) / Math.log(0.985));

for (const motion of ["no-preference", "reduce"] as const) {
  test(`500 nodes lay out once, in slices, with a small page (motion: ${motion})`, async ({ page }) => {
    const mock = await mockBackend(page);
    let requests = 0;
    await page.route(new RegExp(`/graph/${PID}/subgraph`), (r) => {
      requests++;
      return r.fulfill({ status: 200, contentType: "application/json", headers: { "x-graph-version": "1" }, body: JSON.stringify({ nodes, edges, total_nodes: 9000, page: 1 }) });
    });
    await page.emulateMedia({ reducedMotion: motion });
    await page.addInitScript(() => {
      const w = window as unknown as { draws: number; layouts: number };
      w.draws = w.layouts = 0;
      const clear = CanvasRenderingContext2D.prototype.clearRect;
      CanvasRenderingContext2D.prototype.clearRect = function (...args) {
        w.draws++;
        clear.apply(this, args);
      };
      new MutationObserver((all) =>
        all.forEach((m) => {
          if ((m.target as HTMLElement).dataset.layout === "running") w.layouts++;
        }),
      ).observe(document, { subtree: true, attributeFilter: ["data-layout"] });
    });
    await page.goto("/graph");
    await expect(page.getByTestId("graph-summary")).toContainText("500 of 9,000 functions");
    await expect(page.locator('[data-layout="done"]')).toBeVisible({ timeout: 25_000 });
    // the server says there is a newer analysis: the page asks again, once, and gets the same graph back
    const before = requests;
    const refetched = page.waitForResponse((r) => r.url().includes("/subgraph"));
    mock.ws()?.send(JSON.stringify({ type: "ready", version: 2 }));
    await (await refetched).finished();
    expect(requests).toBe(before + 1);
    // the reply is rendered before the next two frames
    await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
    const { draws, layouts, elements } = await page.evaluate(() => {
      const w = window as unknown as { draws: number; layouts: number };
      return { draws: w.draws, layouts: w.layouts, elements: document.getElementsByTagName("*").length };
    });

    expect(before).toBe(1); // a socket becoming ready asks for nothing again
    expect(layouts).toBe(1); // the resync returns the same graph: no new layout
    expect(elements).toBeLessThan(600); // a canvas: the DOM does not grow with the graph
    // reduced motion draws only results; otherwise one draw per slice, never more than one per tick
    expect(draws).toBeLessThanOrEqual(motion === "reduce" ? 6 : TICKS + 6);
    // several slices: the layout yields to input instead of running in one long task
    if (motion !== "reduce") expect(draws).toBeGreaterThan(3);
  });
}
