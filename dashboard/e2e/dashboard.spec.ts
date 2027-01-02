// dashboard.spec.ts — mocked-backend e2e: overview, error/retry, explorer, patches, live WS, 401 prompt.
import { expect, test } from "@playwright/test";
import { mockBackend, PID } from "./mock";

test("overview renders health and top risks", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await expect(page.getByText("1.2.3")).toBeVisible();
  await expect(page.getByTestId("top-risk").first()).toContainText("process_payment");
  await expect(page.getByTestId("top-risk")).toHaveCount(5);
  await expect(page.getByTestId("top-risk").first()).toContainText("Input can reach a shell command");
  await expect(page.getByTestId("top-risk").first()).toContainText("Critical");
  await expect(page.getByRole("img", { name: /Health score 62/ })).toBeVisible();
  await expect(page.getByRole("img", { name: "Health 0.62, up 0.04 over 7 days" })).toBeVisible();
  await expect(page.getByText("▲", { exact: false }).first()).toBeVisible();
});

test("empty history shows the trend placeholder", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noHistory = true;
  await page.goto("/");
  await expect(page.getByText("Trend appears after the next analysis")).toBeVisible();
});

test("backend down shows error state and retry recovers", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.down = true;
  await page.goto("/");
  await expect(page.getByRole("alert").first()).toContainText(/Cannot reach/);
  mock.state.down = false;
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
});

test("graph explorer: load, search, select, blast radius, patches", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/graph");
  await expect(page.getByTestId("graph-summary")).toContainText("6 of 6 functions");
  await expect(page.getByTestId("graph-canvas")).toBeVisible();

  await page.getByPlaceholder("Search functions").fill("pay");
  await expect(page.getByTestId("graph-summary")).toContainText("1 of 1 functions");
  await expect(page).toHaveURL(/q=pay/);
  expect(mock.graphRequests.some((s) => s.includes("q=pay"))).toBe(true);
  expect(mock.requests.filter((s) => /\/graph\/[^/]+\?/.test(s))).toEqual([]); // the whole graph is never loaded
  await page.getByPlaceholder("Search functions").fill("");
  await expect(page.getByTestId("graph-summary")).toContainText("6 of 6");

  await page.getByLabel("Include tests").check();
  await expect.poll(() => mock.graphRequests.some((s) => s.includes("include_tests=true"))).toBe(true);
  await page.getByLabel("Include tests").uncheck();

  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const panel = page.getByTestId("function-panel");
  await expect(panel).toContainText("/src/pay.py:10-40");
  await expect(panel.getByTestId("blast-entry")).toContainText("process_payment › handler");
  await expect(panel).toContainText("charge_card"); // callee
  const sim = panel.getByTestId("similar-entry");
  await expect(sim).toContainText("charge_card");
  await expect(sim).toContainText("1.");
  await expect(sim).not.toContainText("87%"); // a rank, not a score
  await expect(panel.getByText("matches words only")).toHaveCount(0);
  await sim.click();
  await expect(panel.getByRole("heading", { name: "charge_card" })).toBeVisible();
  await expect(panel.getByRole("region", { name: "Related functions" })).toHaveCount(0); // f2 has none

  await panel.getByRole("button", { name: "Generate patches" }).click();
  const patch = page.getByTestId("patch");
  await expect(patch).toContainText("verified");
  await expect(patch.getByText("+except Exception:")).toBeVisible();
  await expect(patch.getByText("-except:", { exact: true })).toBeVisible();
});

test("canvas click selects a node", async ({ page }) => {
  await mockBackend(page);
  await page.emulateMedia({ reducedMotion: "reduce" }); // layout settles synchronously
  await page.goto("/graph");
  const canvas = page.getByTestId("graph-canvas");
  await expect(canvas).toBeVisible();
  const box = await canvas.boundingBox();
  if (!box) throw new Error("no canvas box");
  // Scan a coarse grid for a hit: some point must land on a node of the 6-node graph.
  let selected = false;
  for (let gx = 0.3; gx <= 0.7 && !selected; gx += 0.04) {
    for (let gy = 0.3; gy <= 0.7 && !selected; gy += 0.04) {
      await page.mouse.click(box.x + box.width * gx, box.y + box.height * gy);
      selected = await page.getByTestId("function-panel").isVisible();
    }
  }
  expect(selected).toBe(true);
});

test("WS events drive progress, refresh and failure toast", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/graph");
  await expect(page.getByTestId("graph-summary")).toBeVisible();
  await expect(page.getByText("live: open")).toBeVisible();
  const before = mock.graphRequests.length;
  const ws = mock.ws();
  if (!ws) throw new Error("socket not connected");

  ws.send(JSON.stringify({ type: "analysis_started", job_id: "j", files: 4, full: false }));
  ws.send(JSON.stringify({ type: "analysis_progress", job_id: "j", stage: "embed", done: 2, total: 4 }));
  await expect(page.getByTestId("progress-label")).toContainText("embed 2/4");
  await expect(page.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");

  ws.send(JSON.stringify({ type: "health_update", job_id: "j", score: 0.7, functions: 6, edges: 5, elapsed_ms: 10, version: 3 }));
  await expect(page.getByTestId("progress-label")).toHaveCount(0);
  await expect.poll(() => mock.graphRequests.length).toBeGreaterThan(before);

  ws.send(JSON.stringify({ type: "analysis_failed", job_id: "j2", error: "parser crashed" }));
  await expect(page.getByRole("alert").filter({ hasText: "parser crashed" })).toBeVisible();
});

test("401 prompts for a token and retries with it", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.needAuth = true;
  await page.goto("/");
  const dialog = page.getByRole("dialog", { name: "API token required" });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel("API token").fill("tok-123");
  await dialog.getByRole("button", { name: "Save token" }).click();
  await expect(page.getByTestId("top-risk").first()).toBeVisible();
  expect(mock.authHeaders).toContain("Bearer tok-123");
});

test("overview with no medium/high shows the honest success state", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noRisks = true;
  await page.goto("/");
  await expect(page.getByText("No security risks found.")).toBeVisible();
  await expect(page.getByText("0 high · 0 medium · 6 low")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Most complex functions" })).toBeVisible();
  await expect(page.getByTestId("top-risk").first()).toContainText(/\d+ lines · 4 branches/);
  await expect(page.getByTestId("top-risk").first()).toContainText("Low");
});

test("overview with risks keeps 'Highest risk' and shows band + reason", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Highest risk" })).toBeVisible();
  await expect(page.getByTestId("top-risk").nth(3)).toContainText(/Medium|Low|High/);
});

test("function panel explains the score: breakdown, fixes, taint, band", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/graph");
  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const why = page.getByRole("region", { name: "Why this score" });
  await expect(why).toContainText("0.91 Critical");
  const rows = why.getByTestId("breakdown-row");
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText("Shell command injection");
  await expect(rows.first()).toContainText("+0.70");
  await expect(rows.first()).toContainText("Fix:");
  await expect(why).toContainText("Size/branching: 31 lines, 4 branches");
  await expect(why).toContainText("subprocess.run: reachable from request data");
  await expect(why).toContainText("os.system: constant arguments, lower risk");
});

test("graph list is honest when nothing is risky", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.noRisks = true;
  await page.goto("/graph");
  await expect(page.getByRole("heading", { name: "Most complex functions" })).toBeVisible();
  await expect(page.getByRole("list", { name: "Graph legend" })).toContainText("size = connections");
});

test("graph hover focus draws without errors and a node can be hovered then left", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await mockBackend(page);
  await page.goto("/graph");
  const box = await page.getByTestId("graph-canvas").boundingBox();
  if (!box) throw new Error("no canvas");
  for (let x = box.x + 100; x < box.x + box.width - 100; x += 40) await page.mouse.move(x, box.y + box.height / 2);
  await page.mouse.move(box.x + 5, box.y + box.height - 5);
  await page.waitForTimeout(300);
  expect(errors).toEqual([]);
});

test("related functions: hidden when empty", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.similar = "none";
  await page.goto("/graph");
  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const panel = page.getByTestId("function-panel");
  await expect(panel).toContainText("Why this score");
  await expect(panel.getByRole("region", { name: "Related functions" })).toHaveCount(0);
});

test("related functions: inline error on failure", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.similar = "error";
  await page.goto("/graph");
  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const panel = page.getByTestId("function-panel");
  await expect(panel.getByRole("region", { name: "Related functions" }).getByRole("alert")).toContainText("Backend error 500");
});

test("related functions: says when they only match words", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.similar = "words";
  await page.goto("/graph");
  await page.getByRole("button", { name: /process_payment/ }).first().click();
  const related = page.getByTestId("function-panel").getByRole("region", { name: "Related functions" });
  await expect(related).toContainText("matches words only");
  await expect(related.getByTestId("similar-entry")).toContainText("charge_card");
});

test("files that failed to parse are called out after an analysis", async ({ page }) => {
  const mock = await mockBackend(page);
  await page.goto("/graph");
  await expect(page.getByText("live: open")).toBeVisible();
  const ws = mock.ws();
  if (!ws) throw new Error("socket not connected");
  ws.send(JSON.stringify({ type: "health_update", job_id: "j", score: 0.7, functions: 6, edges: 5, elapsed_ms: 10, version: 3, failed_files: ["a.py", "b.py"] }));
  await expect(page.getByRole("alert").filter({ hasText: "2 files failed to parse" })).toBeVisible();
});

test("code search: from any page, a result opens the panel through ?fn=; failures are shown", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/security");
  const search = page.getByRole("region", { name: "Search code by description" });
  const input = search.getByLabel("Describe the code you are looking for");
  await input.fill("where do we charge a card");
  await input.press("Enter");
  await expect(search).toContainText("words only");
  await search.getByTestId("search-result").click();
  await expect(page).toHaveURL(/\/security\?.*fn=f2/);
  await expect(page.getByRole("complementary", { name: "Function details" }).getByRole("heading", { name: "charge_card" })).toBeVisible();
  await expect(search.getByTestId("search-result")).toHaveCount(0);

  await input.fill("boom");
  await input.press("Enter");
  await expect(search.getByRole("alert")).toContainText("Search failed");
  await input.press("Escape"); // closes the results, not the panel
  await expect(search.getByRole("alert")).toHaveCount(0);
  await expect(page).toHaveURL(/fn=f2/);
});

test("a URL-backed checkbox keeps the click (router updates are not deferred)", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/graph");
  const box = page.getByLabel("Include tests");
  await expect(box).toBeVisible();
  // read in the same task as the click: a deferred URL update leaves the box reverted here
  expect(await box.evaluate((el: HTMLInputElement) => (el.click(), el.checked))).toBe(true);
  await expect(page).toHaveURL(/tests=1/);
});

test("code search: a late reply never overwrites a newer one", async ({ page }) => {
  await mockBackend(page);
  await page.goto("/security");
  const search = page.getByRole("region", { name: "Search code by description" });
  const input = search.getByLabel("Describe the code you are looking for");
  const slow = page.waitForResponse((r) => r.url().includes("q=slow"));
  await input.fill("slow");
  await input.press("Enter");
  await input.fill("fast");
  await input.press("Enter");
  await expect(search).toContainText("No functions found");
  await (await slow).finished();
  await page.waitForTimeout(100); // the stale reply has been handled by now
  await expect(search).toContainText("No functions found");
  await expect(search.getByTestId("search-result")).toHaveCount(0);
});

test("break it: progress, what was seen to break, red in the graph, kept while looking around", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.breaking = "slow";
  await page.goto("/graph?fn=f1");
  const region = page.getByTestId("function-panel").getByRole("region", { name: "Break it" });
  await region.getByRole("button", { name: "Break it", exact: true }).click();
  await expect(region.getByRole("status")).toContainText("broken run 1 (3 tests)");
  expect(JSON.parse(mock.posts[0])).toEqual({ project_id: PID, function_id: "f1" });
  // another function cannot be broken meanwhile, and does not show this run as its own
  await page.getByTestId("function-panel").getByRole("button", { name: "charge_card", exact: true }).first().click();
  await expect(region.getByRole("button", { name: "Breaking another function..." })).toBeDisabled();
  await expect(region.getByRole("status")).toHaveCount(0);
  mock.state.breaking = undefined;
  await expect(region.getByRole("button", { name: "Break it", exact: true })).toBeEnabled();
  await expect(page.getByTestId("broken-legend")).toHaveCount(0);

  await page.goBack();
  await expect(region.getByRole("list", { name: "Breaks with it (seen)" })).toContainText("handler");
  await expect(region.getByRole("list", { name: "Calls it and copes (seen)" })).toContainText("charge_card");
  await expect(region.getByRole("alert")).toContainText("stopped after 12 broken runs");
  await expect(page.getByTestId("broken-legend")).toHaveText("Red rings: 1 seen to break with process_payment");
  await page.screenshot({ path: test.info().outputPath("broken.png") });
  await region.getByRole("button", { name: /handler/ }).click();
  await expect(page).toHaveURL(/fn=f6/);
});

test("break it: says why it cannot", async ({ page }) => {
  const mock = await mockBackend(page);
  mock.state.breaking = "off";
  await page.goto("/graph?fn=f1");
  const region = page.getByTestId("function-panel").getByRole("region", { name: "Break it" });
  const press = () => region.getByRole("button", { name: "Break it", exact: true }).click();
  await press();
  await expect(region.getByRole("alert")).toContainText("AXIOM_TEST_COMMAND");
  mock.state.breaking = "fails";
  await press();
  await expect(region.getByRole("alert")).toContainText("no test runs this function");
});
