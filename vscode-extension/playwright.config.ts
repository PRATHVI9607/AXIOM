// playwright.config.ts — e2e config: the packaged extension in a real VS Code window against a real backend.
import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  timeout: 90_000,
  expect: { timeout: 15_000 }, // a first answer waits for a backend to start and a scan to finish
  globalSetup: "./e2e/install.ts",
  workers: 2, // each spec file has its own window, folder and backend
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
});
