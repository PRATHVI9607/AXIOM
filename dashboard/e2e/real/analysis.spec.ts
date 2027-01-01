// analysis.spec.ts — adding a project, and the analysis job's progress over the real WebSocket.
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { analyze, API, bearer, signIn, TMP } from "./env";

function project(name: string): string {
  const dir = join(TMP, "projects", name);
  mkdirSync(dir);
  writeFileSync(join(dir, "app.py"), "def load(x):\n    return x\n\n\ndef serve(x):\n    return load(x)\n");
  return dir;
}

async function create(request: APIRequestContext, name: string, root_path: string): Promise<string> {
  const res = await request.post(`${API}/projects`, { headers: bearer(), data: { name, root_path, languages: [] } });
  expect(res.status(), await res.text()).toBe(201);
  return ((await res.json()) as { id: string }).id;
}

test("add a project from the page and see it analysed", async ({ page }) => {
  const dir = project("added");
  await signIn(page);
  await page.goto("/settings");
  const form = page.getByRole("form", { name: "Add project" });
  await form.getByLabel("Project name").fill("added");
  await form.getByLabel("Absolute folder path").fill(dir);
  await form.getByRole("button", { name: "Add and analyze" }).click();
  await expect(page.getByRole("button", { name: "Switch project" })).toContainText("added");
  await page.getByRole("link", { name: "Overview", exact: true }).click();
  await expect(page.getByTestId("top-risk").filter({ hasText: "serve" })).toBeVisible();
});

test("the socket reports start, progress and the new health, and the page follows", async ({ page, request }) => {
  const dir = project("watched");
  const id = await create(request, "watched", dir);
  const events: string[] = [];
  page.on("websocket", (ws) => ws.on("framereceived", (f) => events.push((JSON.parse(String(f.payload)) as { type: string }).type)));
  await signIn(page, id);
  await page.goto("/");
  await expect(page.getByText("Nothing analyzed yet")).toBeVisible();
  await expect(page.getByText("Live: open")).toBeVisible();
  await analyze(request, id);
  await expect(page.getByTestId("top-risk").filter({ hasText: "serve" })).toBeVisible();
  expect(events).toEqual(expect.arrayContaining(["ready", "analysis_started", "analysis_progress", "health_update"]));
});

test("an analysis that finishes before the socket is ready still reaches the page", async ({ page, request }) => {
  const id = await create(request, "late", project("late"));
  let open = (): void => undefined;
  const gate = new Promise<void>((done) => (open = done));
  // The real server, reached only once the gate opens: its events are over by then.
  await page.routeWebSocket(/\/ws\//, (ws) => {
    const held: (string | Buffer)[] = [];
    let server: ReturnType<typeof ws.connectToServer> | undefined;
    ws.onMessage((m) => (server ? server.send(m) : held.push(m)));
    void gate.then(() => {
      server = ws.connectToServer();
      held.forEach((m) => server?.send(m));
    });
  });
  await signIn(page, id);
  await page.goto("/");
  await expect(page.getByText("Nothing analyzed yet")).toBeVisible();
  await analyze(request, id);
  open();
  await expect(page.getByText("Live: open")).toBeVisible();
  await expect(page.getByTestId("top-risk").filter({ hasText: "serve" })).toBeVisible();
});
