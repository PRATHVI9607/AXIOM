// theme.spec.ts — light and dark: the system decides until the user does, and every text is readable in both.
import { expect, test, type Page } from "@playwright/test";
import { mockBackend } from "./mock";

const theme = (page: Page) => page.evaluate(() => document.documentElement.dataset.theme);

test("follows the system, and a choice is kept", async ({ page }) => {
  await mockBackend(page);
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  expect(await theme(page)).toBe("light");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect.poll(() => theme(page)).toBe("dark");
  await page.getByRole("button", { name: "Use light theme" }).click();
  expect(await theme(page)).toBe("light");
  await page.reload();
  expect(await theme(page)).toBe("light");
  await page.goto("/settings");
  await expect(page.getByRole("radio", { name: "light" })).toBeChecked();
  await page.getByText("system", { exact: true }).click();
  expect(await theme(page)).toBe("dark");
});

/** Texts under WCAG AA (4.5 to 1) against what is really painted behind them. */
const unreadable = (page: Page) =>
  page.evaluate(() => {
    const ctx = document.createElement("canvas").getContext("2d", { willReadFrequently: true }) as CanvasRenderingContext2D;
    const over = (colors: string[]): number[] => {
      ctx.clearRect(0, 0, 1, 1);
      for (const c of colors) {
        ctx.fillStyle = c;
        ctx.fillRect(0, 0, 1, 1);
      }
      return [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3);
    };
    const light = (rgb: number[]) => {
      const [r, g, b] = rgb.map((v) => (v / 255 <= 0.04045 ? v / 255 / 12.92 : ((v / 255 + 0.055) / 1.055) ** 2.4));
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const bad: string[] = [];
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      const el = walk.currentNode.parentElement as HTMLElement;
      const text = walk.currentNode.textContent?.trim();
      if (!text || !el.checkVisibility() || el.closest("script, style, option, .sr-only, :disabled")) continue;
      const behind: string[] = [];
      for (let e: Element | null = el; e; e = e.parentElement) behind.unshift(getComputedStyle(e).backgroundColor);
      const [a, b] = [light(over(behind)), light(over([...behind, getComputedStyle(el).color]))];
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (ratio < 4.5) bad.push(`${ratio.toFixed(2)} ${text.slice(0, 40)}`);
    }
    return [...new Set(bad)];
  });

const PAGES = ["/", "/graph?fn=f1", "/security", "/settings", "/login", ...["overview", "dead", "cycles", "hotspots", "modules", "duplicates"].map((t) => `/insights?tab=${t}`)];
for (const colorScheme of ["light", "dark"] as const)
  test(`every text is readable: ${colorScheme}`, async ({ page }) => {
    await mockBackend(page);
    await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    const bad: Record<string, string[]> = {};
    for (const url of PAGES) {
      await page.goto(url);
      await expect(page.locator("main h1")).toBeVisible();
      await expect(page.locator("[aria-busy=true]")).toHaveCount(0);
      if (url === "/security") {
        await page.getByRole("button", { name: "Scan for fixes" }).first().click();
        await page.getByTestId("patch").first().waitFor();
      }
      if (url.startsWith("/graph")) {
        await page.getByRole("button", { name: "Break it", exact: true }).click();
        await page.getByTestId("broken-legend").waitFor();
      }
      const found = await unreadable(page);
      if (found.length) bad[url] = found;
    }
    expect(bad).toEqual({});
  });

test("no page is wider than a phone", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockBackend(page);
  const wide: string[] = [];
  for (const url of PAGES) {
    await page.goto(url);
    await expect(page.locator("main h1")).toBeVisible();
    await expect(page.locator("[aria-busy=true]")).toHaveCount(0);
    const by = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    if (by > 0) wide.push(`${url} by ${by}px`);
  }
  expect(wide).toEqual([]);
});
