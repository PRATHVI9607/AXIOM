// env.ts — what the real-backend specs share: paths, credentials and the state the setup project leaves behind.
import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

const env = (name: string): string => process.env[`AXIOM_E2E_${name}`] as string;

export const TMP = env("TMP");
export const ROOT = join(TMP, "projects", "shop");
export const OTHER = join(TMP, "projects", "other");
export const PASSWORD = env("PASSWORD");
export const STATE_FILE = join(TMP, "state.json");
export const API = "/api/v1";

export interface State {
  token: string;
  strangerToken: string;
  pid: string;
  foreignPid: string;
}
export const state = (): State => JSON.parse(readFileSync(STATE_FILE, "utf8")) as State;
export const bearer = (token = state().token) => ({ Authorization: `Bearer ${token}` });

/** An access token signed with the run's secret that ran out an hour ago. */
export function expiredToken(): string {
  const now = Math.floor(Date.now() / 1000);
  const part = (o: object) => Buffer.from(JSON.stringify(o)).toString("base64url");
  const body = `${part({ alg: "HS256", typ: "JWT" })}.${part({ sub: "user:e2e-owner", type: "access", jti: "e2e", iat: now - 7200, exp: now - 3600 })}`;
  return `${body}.${createHmac("sha256", env("JWT_SECRET")).update(body).digest("base64url")}`;
}

export async function getJson<T>(request: APIRequestContext, path: string, token?: string): Promise<T> {
  const res = await request.get(`${API}${path}`, { headers: bearer(token) });
  expect(res.ok(), `${path}: ${await res.text()}`).toBe(true);
  return (await res.json()) as T;
}

/** Start a workspace scan and wait for the job to finish. */
export async function analyze(request: APIRequestContext, pid: string, token?: string): Promise<void> {
  const res = await request.post(`${API}/analyze/workspace?project_id=${pid}`, { headers: bearer(token) });
  expect(res.ok(), await res.text()).toBe(true);
  const { job_id } = (await res.json()) as { job_id: string };
  await expect
    .poll(async () => (await getJson<{ status: string }>(request, `/analyze/jobs/${job_id}`, token)).status, { timeout: 90_000 })
    .toBe("done");
}

/** Signed in (token for this tab) with the shared project selected. */
export async function signIn(page: Page, pid = state().pid): Promise<void> {
  await page.addInitScript(
    ([token, project]) => {
      sessionStorage.setItem("axiom_token", token);
      localStorage.setItem("axiom_project", project);
    },
    [state().token, pid],
  );
}

export interface Fn {
  id: string;
  label: string;
  file_path: string;
  risk_score: number;
}
/** The analysed function with this exact name in a file ending with `file`. */
export async function fn(request: APIRequestContext, label: string, file: string): Promise<Fn> {
  const { items } = await getJson<{ items: Fn[] }>(request, `/graph/${state().pid}/functions?q=${label}&limit=200`);
  const hit = items.find((f) => f.label === label && f.file_path.endsWith(file));
  expect(hit, `${label} in ${file}`).toBeTruthy();
  return hit as Fn;
}
