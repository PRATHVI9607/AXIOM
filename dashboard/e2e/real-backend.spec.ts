// real-backend.spec.ts — full-stack e2e against a live backend; set AXIOM_E2E_BASE_URL (e.g. http://127.0.0.1:8765). Vite proxies to it.
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "@playwright/test";

const base = process.env.AXIOM_E2E_BASE_URL;
test.skip(!base, "AXIOM_E2E_BASE_URL not set");

const DUP = (name: string, arg: string) =>
  `def ${name}(${arg}):\n    total = 0\n    for item in ${arg}:\n        if item.price > 0 and item.qty > 0:\n            total += item.price * item.qty\n        else:\n            total -= 1\n    return total\n`;

test("insights: cycle with its cut edge, dead helper and duplicate group from a real analysis", async ({ page, request }) => {
  test.setTimeout(120_000);
  const dir = mkdtempSync(join(tmpdir(), "axiom-e2e-ins-"));
  writeFileSync(join(dir, "a.py"), "from b import helper\n\n\ndef run(x):\n    return helper(x) + 1\n");
  writeFileSync(
    join(dir, "b.py"),
    "import a\n\n\ndef helper(x):\n    if x > 100:\n        return a.run(x - 1)\n    return x * 2\n\n\ndef _old_parse(text):\n    parts = text.split(',')\n    return [p.strip() for p in parts if p]\n",
  );
  writeFileSync(join(dir, "c.py"), `${DUP("total_a", "items")}\n\n${DUP("total_b", "things")}`);
  const created = await request.post(`${base}/api/v1/projects`, { data: { name: "e2e-ins", root_path: dir, languages: [] } });
  expect(created.ok(), await created.text()).toBe(true);
  const { id } = (await created.json()) as { id: string };
  try {
    const job = await request.post(`${base}/api/v1/analyze/workspace?project_id=${id}`);
    const { job_id } = (await job.json()) as { job_id: string };
    await expect
      .poll(async () => ((await (await request.get(`${base}/api/v1/analyze/jobs/${job_id}`)).json()) as { status: string }).status, { timeout: 90_000 })
      .toMatch(/done|complete|succe/i);
    await page.addInitScript((pid) => localStorage.setItem("axiom_project", pid), id);

    await page.goto("/insights?tab=cycles");
    await expect(page.getByTestId("cycle-item")).toHaveCount(1);
    await expect(page.getByTestId("cycle-edge")).toHaveCount(2); // a -> b, b -> a: no bogus self edge
    const cut = page.locator('[data-testid="cycle-edge"][data-cut="true"]');
    await expect(cut).toHaveCount(1);
    await expect(cut).toContainText("b.py");
    await expect(cut).toContainText("cut here");
    await expect(page.getByTestId("cut-suggestion")).toContainText("a.py");

    await page.goto("/insights?tab=dead");
    await expect(page.getByTestId("dead-group").filter({ hasText: "b.py" })).toContainText("_old_parse");

    await page.goto("/insights?tab=duplicates");
    await expect(page.getByTestId("clone-group")).toHaveCount(1);
    await expect(page.getByTestId("clone-group")).toContainText("total_a");
    await expect(page.getByTestId("clone-group")).toContainText("total_b");
  } finally {
    await request.delete(`${base}/api/v1/projects/${id}`);
    rmSync(dir, { recursive: true, force: true });
  }
});

test("analyze a real project, inspect blast radius, generate a verified patch", async ({ page, request }) => {
  test.setTimeout(120_000);
  const dir = mkdtempSync(join(tmpdir(), "axiom-e2e-"));
  writeFileSync(join(dir, "chain.py"), "def c():\n    return 1\n\n\ndef b():\n    return c()\n\n\ndef a():\n    return b()\n");
  writeFileSync(
    join(dir, "vuln.py"),
    "import subprocess\n\n\ndef run_it(path):\n    subprocess.run(f\"ls -l {path}\", shell=True)\n\n\ndef lookup(cur, name):\n    cur.execute(f\"SELECT * FROM t WHERE n = '{name}'\")\n",
  );

  const created = await request.post(`${base}/api/v1/projects`, { data: { name: "e2e", root_path: dir, languages: [] } });
  expect(created.ok(), await created.text()).toBe(true);
  const { id } = (await created.json()) as { id: string };
  try {
    const job = await request.post(`${base}/api/v1/analyze/workspace?project_id=${id}`);
    expect(job.ok()).toBe(true);
    const { job_id } = (await job.json()) as { job_id: string };
    await expect
      .poll(async () => ((await (await request.get(`${base}/api/v1/analyze/jobs/${job_id}`)).json()) as { status: string }).status, { timeout: 90_000 })
      .toMatch(/done|complete|succe/i);

    await page.addInitScript((pid) => localStorage.setItem("axiom_project", pid), id);
    await page.goto("/");
    await expect(page.getByRole("img", { name: /Health score \d+ out of 100/ })).toBeVisible();
    await expect(page.getByTestId("top-risk").first()).toBeVisible();

    await page.goto("/graph");
    await expect(page.getByTestId("graph-summary")).toContainText("functions");
    await page.getByRole("button", { name: /^c\s/ }).click();
    const panel = page.getByTestId("function-panel");
    const entries = panel.getByTestId("blast-entry");
    await expect(entries.filter({ has: page.getByRole("button", { name: "b", exact: true }) })).toHaveCount(1);
    await expect(entries.filter({ has: page.getByRole("button", { name: "a", exact: true }) })).toHaveCount(1);
    await expect(panel).toContainText("c › b › a");

    // Patches target the vulnerable file: open one of its functions.
    await page.goto("/graph");
    await page.getByRole("button", { name: /^run_it\s/ }).click();
    await panel.getByRole("button", { name: "Generate patches" }).click();
    const patch = page.getByTestId("patch").first();
    await expect(patch).toBeVisible();
    await expect(patch).toContainText("verified");
    await expect(patch.locator("pre div").filter({ hasText: /^[+-]/ }).first()).toBeVisible();
  } finally {
    await request.delete(`${base}/api/v1/projects/${id}`);
    rmSync(dir, { recursive: true, force: true });
  }
});
