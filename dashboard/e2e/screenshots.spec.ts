// screenshots.spec.ts — visual self-check: every page and Insights tab at desktop and mobile, run only with SCREENSHOTS=1.
import { mkdirSync } from "node:fs";
import { test } from "@playwright/test";
import { mockBackend } from "./mock";

test.skip(!process.env.SCREENSHOTS, "set SCREENSHOTS=1");
const OUT = "/tmp/claude-1000/axiom-shots";
const THEMES = ["dark", "light"] as const;
const SIZES = { desktop: { width: 1440, height: 900 }, mobile: { width: 390, height: 844 } };
const PAGES: [string, string][] = [
  ["overview", "/"],
  ["graph", "/graph"],
  ["function", "/graph?fn=f1"],
  ["security", "/security"],
  ["settings", "/settings"],
  ...["overview", "dead", "cycles", "hotspots", "modules", "duplicates"].map((t): [string, string] => [`insights-${t}`, `/insights?tab=${t}`]),
];

for (const [size, viewport] of Object.entries(SIZES)) {
  for (const [name, url] of PAGES) for (const theme of THEMES) {
    test(`${name} ${size} ${theme}`, async ({ page }) => {
      mkdirSync(OUT, { recursive: true });
      await page.setViewportSize(viewport);
      await mockBackend(page);
      await page.emulateMedia({ reducedMotion: "reduce", colorScheme: theme });
      await page.goto(url);
      await page.waitForTimeout(600);
      if (name === "security") {
        await page.getByRole("button", { name: "Scan for fixes" }).first().click();
        await page.getByTestId("patch").first().waitFor();
      }
      if (name === "function") {
        await page.getByRole("button", { name: "Break it", exact: true }).click();
        await page.getByTestId("broken-legend").waitFor();
        await page.setViewportSize({ width: viewport.width, height: 1900 });
        await page.waitForTimeout(300);
      }
      await page.screenshot({ path: `${OUT}/${name}-${size}-${theme}.png`, fullPage: true });
    });
  }
}
