// playwright.config.ts — e2e config: serves the Vite dev server; mocked-backend specs run by default.
import { defineConfig } from "@playwright/test";

const PORT = 5199;
export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  use: { baseURL: `http://localhost:${PORT}`, trace: "retain-on-failure" },
  webServer: {
    command: `npx vite --port ${PORT} --strictPort --bypass-lock`, // a running `npm run dev` holds the lock
    port: PORT,
    reuseExistingServer: !process.env.CI,
    env: { AXIOM_BACKEND: process.env.AXIOM_E2E_BASE_URL ?? "http://localhost:8000" }, // vite proxy target for the real-backend spec
  },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
});
