// setup.ts — seeds users and the fixture repo, then creates and analyses one project per user through the real API.
import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { analyze, API, bearer, OTHER, PASSWORD, ROOT, STATE_FILE } from "./env";

test("users, projects and a finished analysis", async ({ request }) => {
  test.setTimeout(120_000);
  const repo = join(import.meta.dirname, "..", "..", "..");
  execFileSync(process.env.AXIOM_E2E_PYTHON as string, [join(import.meta.dirname, "seed.py")], {
    env: { ...process.env, HOME: process.env.AXIOM_E2E_TMP, PYTHONPATH: repo },
    stdio: "pipe",
  });

  const login = async (name: string) => {
    const res = await request.post(`${API}/auth/local`, { data: { email: `${name}@example.com`, password: PASSWORD } });
    expect(res.ok(), await res.text()).toBe(true);
    return ((await res.json()) as { access_token: string }).access_token;
  };
  const create = async (name: string, root_path: string, token: string) => {
    const res = await request.post(`${API}/projects`, { headers: bearer(token), data: { name, root_path, languages: [] } });
    expect(res.status(), await res.text()).toBe(201);
    const { id } = (await res.json()) as { id: string };
    await analyze(request, id, token);
    return id;
  };
  const token = await login("owner");
  const strangerToken = await login("stranger");
  const pid = await create("shop", ROOT, token);
  const foreignPid = await create("other", OTHER, strangerToken);
  writeFileSync(STATE_FILE, JSON.stringify({ token, strangerToken, pid, foreignPid }));
});
