// playwright.config.ts — e2e config: builds the app and serves it with `vite preview` on a private port; mocked-backend specs run by default.
import { execSync } from "node:child_process";
import { createServer, type AddressInfo } from "node:net";
import { defineConfig } from "@playwright/test";

// Not the dev server: it transforms modules on demand (slow when the CPU is busy), can reload the page mid-test
// after re-optimizing deps, and shares node_modules/.vite with `npm run dev`.
// Workers re-evaluate this file and inherit the env var, so only the runner builds and picks the port.
if (!process.env.AXIOM_E2E_PORT) {
  // A free port per run: a fixed one let parallel checkouts reuse, then lose, each other's server.
  process.env.AXIOM_E2E_PORT = await new Promise<string>((resolve) => {
    const s = createServer().listen(0, "localhost", () => {
      const { port } = s.address() as AddressInfo;
      s.close(() => resolve(String(port)));
    });
  });
  // Each run builds into its own folder, so an overlapping run of this checkout never empties ours.
  execSync(`npx vite build --outDir dist/e2e-${process.env.AXIOM_E2E_PORT} --emptyOutDir --bypass-lock --logLevel warn`, {
    cwd: import.meta.dirname,
    stdio: "inherit",
  });
}
const PORT = Number(process.env.AXIOM_E2E_PORT);
const OUT = `dist/e2e-${PORT}`;

export default defineConfig({
  testDir: "e2e",
  globalTeardown: "./e2e/teardown.ts",
  timeout: 30_000,
  use: { baseURL: `http://localhost:${PORT}`, trace: "retain-on-failure" },
  webServer: {
    command: `npx vite preview --outDir ${OUT} --port ${PORT} --strictPort --bypass-lock`, // else another preview of this checkout aborts the run
    port: PORT,
    reuseExistingServer: false,
    env: { AXIOM_BACKEND: process.env.AXIOM_E2E_BASE_URL ?? "http://localhost:8000" }, // vite proxy target for the real-backend spec
  },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
});
