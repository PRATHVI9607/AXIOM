// screenshots.spec.ts — visual self-check: every page and Insights tab at desktop and mobile, run only with SCREENSHOTS=1.
import { mkdirSync } from "node:fs";
import { test } from "@playwright/test";
import { mockBackend } from "./mock";

test.skip(!process.env.SCREENSHOTS, "set SCREENSHOTS=1");
const OUT = "/tmp/claude-1000/axiom-shots";
const SIZES = { desktop: { width: 1440, height: 900 }, mobile: { width: 390, height: 844 } };
const PAGES: [string, string][] = [
  ["overview", "/"],
  ["graph", "/graph"],
  ["security", "/security"],
  ["settings", "/settings"],
  ...["overview", "dead", "cycles", "hotspots", "modules", "duplicates"].map((t): [string, string] => [`insights-${t}`, `/insights?tab=${t}`]),
];

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const [name, url] of PAGES) {
    test(`${name} ${size}`, async ({ page }) => {
      mkdirSync(OUT, { recursive: true });
      await page.setViewportSize(viewport);
      await mockBackend(page);
      await page.emulateMedia({ reducedMotion: "reduce" });
      await page.goto(url);
      await page.waitForTimeout(600);
      if (name === "security") {
        await page.getByRole("button", { name: "Scan for fixes" }).first().click();
        await page.getByTestId("patch").first().waitFor();
      }
      await page.screenshot({ path: `${OUT}/${name}-${size}.png`, fullPage: true });
    });
  }
}
