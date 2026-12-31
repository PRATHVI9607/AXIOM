// perf.mjs — measures a built dashboard against a live backend: render time, API payloads, long tasks, bundle size.
// Usage: node perf.mjs <preview-url> <project-id> <dist-dir>
import { readdirSync, readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { chromium } from "@playwright/test";

const [base, project, dist] = process.argv.slice(2);
const PAGES = [
  ["Overview", "/", "[data-testid=top-risk]"],
  ["Graph", "/graph", "[data-testid=graph-canvas]"],
  ["Insights overview", "/insights", "[data-testid=overview-tiles]"],
  ["Dead code", "/insights?tab=dead", "[data-testid=dead-group]"],
  ["Cycles", "/insights?tab=cycles", "[data-testid=cycle-item]"],
  ["Hotspots", "/insights?tab=hotspots", "[data-testid=hotspot-row]"],
  ["Modules", "/insights?tab=modules", "[data-testid=module-matrix]"],
  ["Duplicates", "/insights?tab=duplicates", "[data-testid=clone-group]"],
  ["Security", "/security", "[data-testid=security-file]"],
];
const kb = (n) => `${(n / 1024).toFixed(0)} KB`;

const browser = await chromium.launch();
const payloads = new Map();
for (const [name, path, ready] of PAGES) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await context.addInitScript((id) => {
    localStorage.setItem("axiom_project", id);
    window.__long = [];
    new PerformanceObserver((l) => l.getEntries().forEach((e) => window.__long.push(e.duration))).observe({ type: "longtask", buffered: true });
  }, project);
  const page = await context.newPage();
  page.on("response", async (r) => {
    const u = new URL(r.url());
    if (!u.pathname.startsWith("/api/")) return;
    const key = u.pathname.replace(project, "{id}").replace(/function\/.*/, "function/{fn}") + u.search;
    try {
      payloads.set(key, (await r.body()).length);
    } catch {
      /* context closed before the body arrived */
    }
  });
  const t0 = Date.now();
  let time = "failed";
  try {
    await page.goto(base + path);
    await page.locator(`${ready}, main [role=alert]`).first().waitFor({ timeout: 90_000 });
    time = (await page.locator(ready).count()) ? `${Date.now() - t0} ms` : `error after ${Date.now() - t0} ms`;
  } catch (e) {
    time = `not rendered in ${Date.now() - t0} ms`;
  }
  await page.waitForTimeout(6000); // late work: layout, secondary fetches
  const long = await page.evaluate(() => window.__long);
  console.log(`| ${name} | ${time} | ${long.length} | ${Math.round(Math.max(0, ...long))} ms | ${Math.round(long.reduce((a, b) => a + b, 0))} ms |`);
  await context.close();
}
console.log("\npayloads");
for (const [k, v] of [...payloads].sort()) console.log(`| ${k} | ${kb(v)} |`);
const assets = readdirSync(`${dist}/assets`).filter((f) => f.endsWith(".js"));
const size = (f) => gzipSync(readFileSync(`${dist}/assets/${f}`)).length;
const entry = readFileSync(`${dist}/index.html`, "utf8").match(/src="\/assets\/([^"]+\.js)"/)[1];
console.log(`\nJS total ${kb(assets.reduce((n, f) => n + size(f), 0))} gzip in ${assets.length} chunks; entry ${kb(size(entry))} gzip`);
await browser.close();
