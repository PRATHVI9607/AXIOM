// server.spec.ts — guards the e2e harness: specs must run against this checkout's production build, not a dev server.
import { expect, test } from "@playwright/test";

test("specs run against a production build", async ({ request }) => {
  const html = await (await request.get("/")).text();
  expect(html).toContain('<div id="root">');
  expect(html).not.toContain("/@vite/client"); // the dev server: on-demand transforms and mid-test reloads
});

test("the server ignores another preview's process lock", ({}, testInfo) => {
  // A parallel or orphaned run of this checkout holds the lock.
  expect(testInfo.config.webServer?.command).toContain("--bypass-lock");
});
