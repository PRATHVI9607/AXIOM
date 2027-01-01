// axiomClient.test.ts — the login the client keeps: one refresh for requests refused together, and no mixing of two users.
import { beforeEach, expect, it, vi } from "vitest";
import type * as vscode from "vscode";
import { AxiomClient } from "./axiomClient";

vi.mock("vscode", () => ({ workspace: { getConfiguration: () => ({ get: (_k: string, d: unknown) => d }) } }));

let secrets: Map<string, string>;
/** A server that knows one access token and, like the real one, takes each refresh token once. */
let valid: string;
let refreshes: string[];
let onRefresh: () => void;

const client = () =>
  new AxiomClient({
    secrets: {
      get: async (k: string) => secrets.get(k),
      store: async (k: string, v: string) => void secrets.set(k, v),
      delete: async (k: string) => void secrets.delete(k),
    },
  } as unknown as vscode.ExtensionContext);

beforeEach(() => {
  secrets = new Map([["axiom.token", "old"], ["axiom.refresh", "r0"]]);
  valid = "a0";
  refreshes = [];
  onRefresh = () => undefined;
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    if (url.endsWith("/auth/refresh")) {
      const { refresh_token } = JSON.parse(String(init.body)) as { refresh_token: string };
      const used = refreshes.includes(refresh_token) || !refresh_token.startsWith("r");
      refreshes.push(refresh_token);
      onRefresh();
      if (used) return Response.json({ detail: "Refresh token already used" }, { status: 401 });
      valid = `a${refreshes.length}`;
      return Response.json({ access_token: valid, refresh_token: `r${refreshes.length}` });
    }
    const ok = (init.headers as Record<string, string>).Authorization === `Bearer ${valid}`;
    return Response.json(ok ? { current_score: 1 } : { detail: "Invalid token" }, { status: ok ? 200 : 401 });
  });
});

it("requests refused together share one refresh and keep the login", async () => {
  const c = client();
  await Promise.all([c.getHealthScore("p"), c.getHealthScore("p"), c.getHealthScore("p")]);
  expect(refreshes).toEqual(["r0"]);
  expect([...secrets]).toEqual([["axiom.token", "a1"], ["axiom.refresh", "r1"]]);
});

it("a refresh another window won does not end the login", async () => {
  refreshes.push("r0");
  onRefresh = () => secrets.set("axiom.token", valid).set("axiom.refresh", "r9");
  await client().getHealthScore("p");
  expect(secrets.get("axiom.refresh")).toBe("r9");
});

it("a login pasted during a refresh is not overwritten by the earlier user's", async () => {
  onRefresh = () => secrets.set("axiom.token", "pasted").set("axiom.refresh", "pasted-r");
  await expect(client().getHealthScore("p")).rejects.toThrow("Invalid token");
  expect([...secrets.values()]).toEqual(["pasted", "pasted-r"]);
});

it("a refused refresh token is dropped and the error is shown", async () => {
  refreshes.push("r0");
  await expect(client().getHealthScore("p")).rejects.toThrow("Invalid token");
  expect(secrets.has("axiom.refresh")).toBe(false);
});

it.each(["raw-key", '{"access_token":"raw-key"}'])("pasting %s drops the earlier login's refresh token", async (pasted) => {
  const c = client();
  await c.saveToken(` ${pasted}\n`);
  await expect(c.getHealthScore("p")).rejects.toThrow("Invalid token");
  expect([...secrets]).toEqual([["axiom.token", "raw-key"]]);
  expect(refreshes).toEqual([]);
});

it("pasting the JSON of a login stores both tokens", async () => {
  await client().saveToken('{"access_token":"a","refresh_token":"r"}');
  expect([...secrets]).toEqual([["axiom.token", "a"], ["axiom.refresh", "r"]]);
});
