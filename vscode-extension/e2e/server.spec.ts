// server.spec.ts — a window on a shared server that needs a login: tokens, live updates from others, outages.
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { createHmac, randomBytes } from "node:crypto";
import { appendFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { backendEnv, freePort, isUp, PYTHON, Window } from "./window";

test.describe.configure({ mode: "serial" });

const secret = randomBytes(32).toString("hex");
const password = randomBytes(18).toString("base64url");
interface Pair {
  access_token: string;
  refresh_token: string;
}

let w: Window;
let tmp: string;
let port: number;
let url: string;
let server: ChildProcess;

const env = () => ({
  ...backendEnv(tmp),
  DATABASE_URL: `sqlite+aiosqlite:///${join(tmp, "server.db")}`,
  AXIOM_AUTH_REQUIRED: "true",
  AXIOM_AUTH_PROVIDER: "local",
  AXIOM_JWT_DEV_SECRET: secret,
  AXIOM_ALLOWED_ROOTS: join(tmp, "shop"),
  AXIOM_E2E_PASSWORD: password,
});
async function start(): Promise<void> {
  server = spawn(PYTHON(), ["-m", "axiom.cli", "serve", "--port", String(port), "--log-level", "warning"], { cwd: tmp, env: env(), stdio: "ignore" });
  await expect.poll(() => isUp(url), { timeout: 40_000 }).toBe(true);
}
async function stop(): Promise<void> {
  if (!server || server.exitCode !== null) return;
  const gone = new Promise((done) => server.once("exit", done));
  server.kill();
  await gone;
}
async function login(): Promise<Pair> {
  const r = await fetch(`${url}/api/v1/auth/local`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email: "owner@example.com", password }),
  });
  expect(r.ok).toBe(true);
  return (await r.json()) as Pair;
}
/** The server as another client of the same user sees it. */
async function api<T>(path: string, body?: object): Promise<T> {
  const r = await fetch(`${url}/api/v1${path}`, {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${(await login()).access_token}` },
    body: body && JSON.stringify(body),
  });
  expect(r.ok, await r.clone().text()).toBe(true);
  return (await r.json()) as T;
}
/** An access token this server signed that ran out an hour ago. */
function expired(): string {
  const now = Math.floor(Date.now() / 1000);
  const part = (o: object) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const body = `${part({ alg: "HS256", typ: "JWT" })}.${part({ sub: "user:e2e-owner", type: "access", jti: "e2e", iat: now - 7200, exp: now - 3600 })}`;
  return `${body}.${createHmac("sha256", secret).update(body).digest("base64url")}`;
}
async function paste(token: string): Promise<void> {
  await w.command("AXIOM: Set API Token");
  await typed(token);
}
async function typed(token: string): Promise<void> {
  await expect(w.input).toHaveAttribute("type", "password");
  await w.input.fill(token);
  await w.input.press("Enter");
  await expect(w.toast("AXIOM token saved").first()).toBeVisible();
  await w.dismissToasts();
}
/** A teammate's tool analyses a file that got one more function. */
async function analysedElsewhere(name: string): Promise<void> {
  const file = join(w.root, "pkg/old.py");
  appendFileSync(file, `\n\ndef ${name}(x):\n    return x\n`);
  const [project] = await api<{ id: string }[]>("/projects");
  await api("/analyze/file", { project_id: project.id, file_path: file, force_reembed: false });
}

test.beforeAll(async () => {
  tmp = Window.prepare();
  port = await freePort();
  url = `http://127.0.0.1:${port}`;
  await start();
  const seed =
    "import os, sqlite3, sys\nfrom axiom.core.security import hash_password\ndb = sqlite3.connect(sys.argv[1])\n" +
    "db.execute(\"INSERT INTO users (id, username, email, password_hash, role) VALUES ('e2e-owner', 'owner', 'owner@example.com', ?, 'developer')\", [hash_password(os.environ['AXIOM_E2E_PASSWORD'])])\ndb.commit()\n";
  execFileSync(PYTHON(), ["-c", seed, join(tmp, "server.db")], { env: env() });
  w = await Window.open(tmp, { "axiom.serverUrl": url, "axiom.autoStartBackend": false });
});
test.afterEach(async ({}, info) => w.picture(info));
test.afterAll(async () => {
  await stop();
  await w?.remove();
});

test("a server that needs a login asks for the token in the side bar, then scans", async () => {
  const view = await w.sidebar();
  await view.locator("#scan").click();
  await expect(view.getByText("API token needed")).toBeVisible();
  await view.locator("#tok").click();
  await typed(JSON.stringify(await login()));
  await view.locator("#scan").click();
  await expect(view.locator("li").first()).toContainText("find", { timeout: 40_000 });
});

test("an analysis started elsewhere shows up by itself", async () => {
  await analysedElsewhere("from_teammate");
  await expect((await w.sidebar()).locator("li", { hasText: "from_teammate" })).toHaveCount(1);
});

test("a wrong token is an error the user sees, and nothing else changes", async () => {
  await paste("not-a-token");
  await w.goto("pkg/prices.py", 2);
  await w.command("AXIOM: Analyze Current File");
  await expect(w.toast("AXIOM analysis failed").first()).toBeVisible();
  await expect((await w.sidebar()).locator("li", { hasText: "find" })).toHaveCount(1);
  await w.dismissToasts();
});

test("an expired access token is renewed, also for live updates and after a restart", async () => {
  await paste(JSON.stringify({ ...(await login()), access_token: expired() }));
  await analysedElsewhere("after_expiry");
  await expect((await w.sidebar()).locator("li", { hasText: "after_expiry" })).toHaveCount(1);
  await w.close();
  w = await Window.open(tmp, { "axiom.serverUrl": url, "axiom.autoStartBackend": false });
  await expect(w.status).toContainText(/AXIOM \d/);
  await w.goto("pkg/db.py", 4);
  await expect(await w.problems()).toHaveCount(1);
});

test("an outage is reported once, and the window recovers with the server", async () => {
  await stop();
  await w.goto("pkg/prices.py", 1);
  for (const key of ["Enter", "Backspace"]) {
    await w.page.keyboard.press(key);
    await w.page.keyboard.press("Control+S");
    await expect(w.toast("could not analyze the saved file")).toHaveCount(1);
  }
  const view = await w.sidebar();
  await view.locator("#scan").click();
  await expect(view.getByText(`AXIOM backend unreachable at ${url}`)).toBeVisible();
  await w.dismissToasts();
  await start();
  await analysedElsewhere("after_outage");
  await view.locator("#scan").click();
  await expect(view.locator("li", { hasText: "after_outage" })).toHaveCount(1, { timeout: 40_000 });
  await expect(w.status).not.toContainText("offline");
});
