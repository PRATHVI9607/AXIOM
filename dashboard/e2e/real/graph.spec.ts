// graph.spec.ts — graph counts, risk sorting and paging, the function panel, search, patches and runtime against real data.
import { expect, test, type Page } from "@playwright/test";
import { API, bearer, fn, getJson, signIn, state, type Fn } from "./env";

test.beforeEach(({ page }) => signIn(page));

const panel = (page: Page) => page.getByTestId("function-panel");

test("the graph shows the nodes and edges the API returns", async ({ page }) => {
  const subgraph = page.waitForResponse((r) => r.url().includes("/subgraph"));
  await page.goto("/graph");
  const g = (await (await subgraph).json()) as { nodes: unknown[]; edges: unknown[]; total_nodes: number };
  const all = await getJson<{ total_nodes: number }>(page.request, `/graph/${state().pid}`);
  expect(g.total_nodes).toBe(all.total_nodes);
  expect(g.edges.length).toBeGreaterThan(0);
  await expect(page.getByTestId("graph-summary")).toHaveText(`${g.nodes.length} of ${g.total_nodes} functions · ${g.edges.length} edges`);
});

test("the function list is riskiest first and pages through every function", async ({ page, request }) => {
  const { items, total } = await getJson<{ items: Fn[]; total: number }>(request, `/graph/${state().pid}/functions?limit=50`);
  expect(total).toBeGreaterThan(25);
  expect(items.map((f) => f.risk_score)).toEqual(items.map((f) => f.risk_score).sort((a, b) => b - a));
  await page.goto("/graph");
  const list = page.getByRole("complementary", { name: "Function list" });
  const rows = list.getByRole("listitem");
  await expect(rows.first()).toContainText(items[0].label);
  await expect(page.getByTestId("page-range")).toHaveText(`1-25 of ${total}`);
  await list.getByRole("button", { name: "Next" }).click();
  await expect(page.getByTestId("page-range")).toHaveText(`26-${Math.min(50, total)} of ${total}`);
  await expect(rows.first()).toContainText(items[25].label);
});

test("hotspots sort both ways on the server", async ({ page }) => {
  await page.goto("/insights?tab=hotspots");
  const table = page.getByRole("table", { name: "Hotspots" });
  const column = () => table.getByTestId("hotspot-row").locator("td:nth-child(6)").allTextContents();
  await table.getByRole("button", { name: "Risk", exact: true }).click();
  await expect(table.locator('th[aria-sort="descending"]')).toContainText("Risk");
  await expect.poll(async () => (await column()).map(Number)).toEqual((await column()).map(Number).sort((a, b) => b - a));
  await table.getByRole("button", { name: "Risk", exact: true }).click();
  await expect(table.locator('th[aria-sort="ascending"]')).toContainText("Risk");
  await expect.poll(async () => (await column()).map(Number)).toEqual((await column()).map(Number).sort((a, b) => a - b));
});

test("function panel: callers, blast radius, and related functions without an embedding model", async ({ page, request }) => {
  const net = await fn(request, "net", "pkg/prices.py");
  await page.goto(`/graph?fn=${encodeURIComponent(net.id)}`);
  await expect(panel(page)).toContainText("pkg/prices.py");
  await expect(panel(page).getByRole("heading", { name: "Callers (1)" })).toBeVisible();
  await expect(panel(page).getByRole("button", { name: "gross", exact: true }).first()).toBeVisible();
  const blast = panel(page).getByTestId("blast-entry");
  await expect(blast.filter({ has: page.getByRole("button", { name: "gross", exact: true }) })).toHaveCount(1);
  await expect(blast.filter({ has: page.getByRole("button", { name: "invoice", exact: true }) })).toHaveCount(1);
  await expect(panel(page)).toContainText("net › gross › invoice");
  const related = panel(page).getByRole("region", { name: "Related functions" });
  await expect(related).toContainText("matches words only");
  await expect(related.getByTestId("similar-entry").first()).toBeVisible();
});

test("test impact API: safe and fast mode select by what changed", async ({ request }) => {
  type Impact = { mode: string; mode_note: string | null; run_all: boolean; tests: { file_path: string }[] };
  for (const mode of ["safe", "fast"]) {
    const res = await request.post(`${API}/insights/${state().pid}/impact`, { headers: bearer(), data: { base: "HEAD~1", mode } });
    expect(res.ok(), await res.text()).toBe(true);
    const body = (await res.json()) as Impact;
    expect(body.mode, body.mode_note ?? "").toBe(mode);
    expect(body.run_all).toBe(false);
    const files = body.tests.map((t) => t.file_path).join(" ");
    expect(files).toContain("test_net.py");
    expect(files).not.toContain("test_other.py");
  }
});

test("function panel: test impact in safe and fast mode, and when everything must run", async ({ page, request }) => {
  const net = await fn(request, "net", "pkg/prices.py");
  await page.goto(`/graph?fn=${encodeURIComponent(net.id)}`);
  const impact = panel(page).getByRole("region", { name: "Test impact" });
  const tests = impact.getByTestId("impact-test");
  const find = impact.getByRole("button", { name: "Find tests" });
  await find.click();
  await expect(impact.getByTestId("impact-mode")).toHaveText("Safe mode.");
  await expect(tests).toHaveText(["tests/test_net.py::test_invoice"]);

  await impact.getByLabel("Mode").selectOption("fast");
  await find.click(); // without a ref there is no coverage to narrow with: says so
  await expect(impact.getByTestId("impact-mode")).toContainText("using safe mode");

  await impact.getByLabel("Changes since git ref").fill("HEAD~1");
  await find.click();
  await expect(impact.getByTestId("impact-mode")).toContainText("fast mode can miss affected tests");
  await expect(tests).toHaveText(["tests/test_net.py::test_invoice"]);
  await expect(impact.getByRole("alert")).toHaveCount(0);

  // no recorded test ever ran this file: nothing can vouch for a narrow selection
  const job = await fn(request, "job_00", "extra/mod00.py");
  await page.goto(`/graph?fn=${encodeURIComponent(job.id)}`);
  await impact.getByLabel("Mode").selectOption("fast");
  await impact.getByLabel("Changes since git ref").fill("HEAD~1");
  await find.click();
  await expect(impact.getByRole("alert")).toContainText("Run the whole test suite: no recorded test ran extra/mod00.py");

  await impact.getByLabel("Changes since git ref").fill("no-such-ref");
  await find.click();
  await expect(impact).toContainText("Backend error 422");
});

test("search without a model ranks by words and says so", async ({ page }) => {
  await page.goto("/");
  const search = page.getByRole("region", { name: "Search code by description" });
  await search.getByRole("searchbox").fill("invoice gross");
  await search.getByRole("searchbox").press("Enter");
  await expect(search).toContainText("match words only");
  await search.getByTestId("search-result").filter({ hasText: "invoice" }).first().click();
  await expect(panel(page)).toContainText("pkg/prices.py");
});

test("security: paged files, a verified rule patch, and the patch listed afterwards", async ({ page, request }) => {
  const files = await getJson<unknown[]>(request, `/graph/${state().pid}/files?limit=200`).then((b) => (b as unknown as { total: number }).total);
  expect(files).toBeGreaterThan(25);
  await page.goto("/security");
  await expect(page.getByTestId("page-range")).toHaveText(`1-25 of ${files}`);
  await page.getByRole("searchbox", { name: "Filter files" }).fill("pkg/db.py");
  const file = page.getByTestId("security-file");
  await expect(file).toHaveCount(1);
  await file.getByRole("button", { name: "Scan for fixes" }).click();
  const patch = file.getByTestId("patch").filter({ hasNotText: "unverified" }).first();
  await expect(patch).toContainText("verified");
  await expect(patch).toBeVisible();
  await expect(patch.locator("pre div").filter({ hasText: /^\+/ }).first()).toBeVisible();
  await expect(patch.getByLabel("Patch diff")).toContainText("+++ b/pkg/db.py");
  const listed = await getJson<{ verified: boolean }[]>(request, `/patches/${state().pid}`);
  expect(listed.some((p) => p.verified)).toBe(true);
});

test("runtime without a tracer says so and keeps working", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByText("Tracer not running")).toBeVisible();
  await expect(page.getByText("0 functions have runtime data.")).toBeVisible();
  await page.goto("/");
  await expect(page.getByText("Static only")).toBeVisible();
});

test("a server with sign-in refuses to run tests, and says so", async ({ page, request }) => {
  const target = (await getJson<{ items: Fn[] }>(request, `/graph/${state().pid}/functions?limit=200`)).items.find((f) => f.file_path.endsWith(".py")) as Fn;
  await page.goto(`/graph?fn=${encodeURIComponent(target.id)}`);
  const region = panel(page).getByRole("region", { name: "Break it" });
  await region.getByRole("button", { name: "Break it", exact: true }).click();
  await expect(region.getByRole("alert")).toContainText("only possible on a local server");
});
