// playwright.config.ts — e2e config: builds the app and serves it with `vite preview`; mocked specs plus specs against a real backend started here.
import { execSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { createServer, type AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig } from "@playwright/test";

const REPO = resolve(import.meta.dirname, "..");
const venv = join(REPO, ".venv/bin/python");
const freePort = () =>
  new Promise<string>((done) => {
    const s = createServer().listen(0, "127.0.0.1", () => {
      const { port } = s.address() as AddressInfo;
      s.close(() => done(String(port)));
    });
  });

// Not the dev server: it transforms modules on demand (slow when the CPU is busy), can reload a page mid-test
// after re-optimizing deps, and shares node_modules/.vite with `npm run dev`.
// Workers re-evaluate this file and inherit the env vars, so only the runner builds, picks ports and secrets.
if (!process.env.AXIOM_E2E_PORT) {
  // free ports per run: fixed ones let parallel checkouts reuse, then lose, each other's server.
  process.env.AXIOM_E2E_PORT = await freePort();
  process.env.AXIOM_E2E_REAL_PORT = await freePort();
  process.env.AXIOM_E2E_API_PORT = await freePort();
  process.env.AXIOM_E2E_TRACER_PORT = await freePort(); // nothing listens: the runtime pages see no tracer
  process.env.AXIOM_E2E_PYTHON ??= existsSync(venv) ? venv : "python";
  process.env.AXIOM_E2E_JWT_SECRET = randomBytes(32).toString("hex");
  process.env.AXIOM_E2E_PASSWORD = randomBytes(18).toString("base64url");
  const tmp = mkdtempSync(join(tmpdir(), "axiom-e2e-"));
  mkdirSync(join(tmp, "projects"));
  process.env.AXIOM_E2E_TMP = tmp;
  // Each run builds into its own folder, so an overlapping run of this checkout never empties ours.
  const out = `dist/e2e-${process.env.AXIOM_E2E_PORT}`;
  // "exit" (not globalTeardown) so it also runs when a server fails to start.
  process.on("exit", () => {
    rmSync(tmp, { recursive: true, force: true });
    rmSync(join(import.meta.dirname, out), { recursive: true, force: true });
  });
  execSync(`npx vite build --outDir ${out} --emptyOutDir --bypass-lock --logLevel warn`, {
    cwd: import.meta.dirname,
    stdio: "inherit",
  });
}
const env = (name: string): string => process.env[`AXIOM_E2E_${name}`] as string;
const TMP = env("TMP");
const API = `http://127.0.0.1:${env("API_PORT")}`;
const preview = (port: string, backend: string) => ({
  // --bypass-lock: else another preview of this checkout aborts the run
  command: `npx vite preview --outDir dist/e2e-${env("PORT")} --port ${port} --strictPort --bypass-lock`,
  port: Number(port),
  reuseExistingServer: false,
  env: { AXIOM_BACKEND: backend },
});

export default defineConfig({
  testDir: "e2e",
  timeout: 30_000,
  use: { trace: "retain-on-failure", browserName: "chromium" },
  webServer: [
    preview(env("PORT"), "http://127.0.0.1:9"), // mocked specs: anything they fail to mock finds no backend
    preview(env("REAL_PORT"), API),
    {
      // `axiom serve` = validate config + run migrations + uvicorn; a failed start fails the run.
      command: `"${env("PYTHON")}" -m axiom.cli serve --port ${env("API_PORT")} --log-level warning`,
      url: `${API}/health`,
      reuseExistingServer: false,
      cwd: TMP,
      env: {
        HOME: TMP, // no user caches, tokens or git config
        PYTHONPATH: REPO,
        DATABASE_URL: `sqlite+aiosqlite:///${TMP}/axiom.db`,
        CHROMA_URL: "",
        AXIOM_CACHE_DIR: join(TMP, "cache"),
        AXIOM_AIR_GAPPED: "true",
        AXIOM_EMBED_PROVIDER: "local",
        AXIOM_EBPF_TRACER_PORT: env("TRACER_PORT"),
        AXIOM_AUTH_REQUIRED: "true",
        AXIOM_AUTH_PROVIDER: "local",
        AXIOM_JWT_DEV_SECRET: env("JWT_SECRET"),
        AXIOM_ALLOWED_ROOTS: join(TMP, "projects"),
        AXIOM_FRONTEND_URL: `http://localhost:${env("REAL_PORT")}`, // the WebSocket origin
        AXIOM_HOST: "127.0.0.1",
      },
    },
  ],
  projects: [
    { name: "mocked", testIgnore: "real/**", use: { baseURL: `http://localhost:${env("PORT")}` } },
    { name: "real-setup", testMatch: "real/setup.ts", use: { baseURL: `http://localhost:${env("REAL_PORT")}` } },
    { name: "real", testMatch: "real/*.spec.ts", dependencies: ["real-setup"], use: { baseURL: `http://localhost:${env("REAL_PORT")}` } },
  ],
});
