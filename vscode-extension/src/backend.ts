// backend.ts — detect / auto-start a local AXIOM backend (bound to 127.0.0.1) for the extension.
import { spawn, type ChildProcess } from "child_process";
import * as fs from "fs";
import * as vscode from "vscode";
import { findVenvLaunchers } from "./util";

let proc: ChildProcess | undefined;
let output: vscode.OutputChannel | undefined;
let starting: Promise<boolean> | undefined;
const START_TIMEOUT_S = 30;
const KILL_GRACE_MS = 5_000;
let venvNoticeShown = false;
let storageDir: string | undefined;

/** Remember the extension's private storage dir: the spawned backend keeps its DB and cwd there. */
export function initBackend(context: vscode.ExtensionContext): void {
  storageDir = context.globalStorageUri.fsPath;
}

function log(): vscode.OutputChannel {
  output ??= vscode.window.createOutputChannel("AXIOM Backend");
  return output;
}

const cfg = () => vscode.workspace.getConfiguration("axiom");

export function serverUrl(): string {
  return cfg().get<string>("serverUrl", "http://localhost:8000").replace(/\/$/, "");
}

function localPort(): string | undefined {
  try {
    const u = new URL(serverUrl());
    return ["localhost", "127.0.0.1", "[::1]"].includes(u.hostname) ? u.port || "8000" : undefined;
  } catch {
    return undefined;
  }
}

export async function isBackendUp(timeoutMs = 1500): Promise<boolean> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return (await fetch(`${serverUrl()}/health`, { signal: ctrl.signal })).ok;
  } catch {
    return false;
  } finally {
    clearTimeout(t);
  }
}

interface Cmd {
  cmd: string;
  args: string[];
  cwd?: string;
}

/** Candidate commands to launch a local backend, tried in order. */
function candidates(port: string): Cmd[] {
  const serve = ["serve", "--host", "127.0.0.1", "--port", port];
  const win = process.platform === "win32";
  const exe = (n: string) => (win ? `${n}.exe` : n);
  const list: Cmd[] = [];

  const configured = cfg().get<string>("backendCommand", "").trim();
  if (configured) {
    const [cmd, ...rest] = configured.split(/\s+/);
    list.push({ cmd, args: [...rest, "--host", "127.0.0.1", "--port", port] });
  }
  const pyPath = cfg().get<string>("pythonPath", "").trim();
  if (pyPath) list.push({ cmd: pyPath, args: ["-m", "axiom.cli", ...serve] });

  // A workspace .venv is code from the opened folder: only run it when the user opted in.
  const venvs = findVenvLaunchers((vscode.workspace.workspaceFolders ?? []).map((f) => f.uri.fsPath), fs.existsSync, win);
  if (cfg().get<boolean>("useWorkspaceVenv", false)) {
    for (const v of venvs) list.push({ cmd: v.cmd, args: v.kind === "axiom" ? serve : ["-m", "axiom.cli", ...serve], cwd: v.dir });
  } else if (venvs.length > 0 && !venvNoticeShown) {
    venvNoticeShown = true;
    void vscode.window.showInformationMessage("AXIOM found a .venv in this workspace but will not run it (it is code from the folder). Enable axiom.useWorkspaceVenv to allow it, or set axiom.pythonPath.");
  }
  // `pip install loki-axiom` puts the `axiom` console script on PATH.
  list.push({ cmd: exe("axiom"), args: serve });
  list.push({ cmd: win ? "python" : "python3", args: ["-m", "axiom.cli", ...serve] });
  return list;
}

/** Resolve true once the backend answers /health; false early if the child exits or the deadline passes. */
async function waitForHealth(child: ChildProcess | undefined, seconds: number): Promise<boolean> {
  for (let i = 0; i < seconds; i++) {
    if (await isBackendUp(1000)) return true;
    if (child && (child.exitCode !== null || child.signalCode !== null)) return false;
    await new Promise((r) => setTimeout(r, 1000));
  }
  return false;
}

/** SIGTERM, then SIGKILL after a grace period; resolves once the child is gone and holds no database lock. */
function kill(child: ChildProcess): Promise<void> {
  // No pid: the spawn itself failed, so there will be no `exit` event.
  if (child.pid === undefined || child.exitCode !== null || child.signalCode !== null) return Promise.resolve();
  return new Promise((resolve) => {
    const force = setTimeout(() => child.kill("SIGKILL"), KILL_GRACE_MS);
    child.once("exit", () => {
      clearTimeout(force);
      resolve();
    });
    child.kill();
  });
}

async function start(): Promise<boolean> {
  const port = localPort();
  if (!port) return false; // remote server: never spawn locally
  if (proc && proc.exitCode === null && !proc.killed) return waitForHealth(proc, START_TIMEOUT_S);
  proc = undefined; // exited or never started: respawn below

  const env = { ...process.env };
  env.AXIOM_EMBED_PROVIDER = env.AXIOM_EMBED_PROVIDER || cfg().get<string>("embedProvider", "local");
  const tests = cfg().get<string>("testCommand", "").trim();
  if (tests) env.AXIOM_TEST_COMMAND = tests;
  let storageCwd: string | undefined;
  if (storageDir) {
    try {
      fs.mkdirSync(storageDir, { recursive: true });
      storageCwd = storageDir;
      env.DATABASE_URL ||= `sqlite+aiosqlite:///${storageDir.replace(/\\/g, "/")}/axiom.db`;
    } catch (e) {
      log().appendLine(`Cannot create storage dir ${storageDir}: ${String(e)}`);
    }
  }

  return vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: "Starting AXIOM backend..." }, async () => {
    const tried = candidates(port);
    log().appendLine(`Looking for a backend (${tried.length} candidates)...`);
    for (const { cmd, args, cwd } of tried) {
      log().appendLine(`  spawn: ${cmd} ${args.join(" ")}${storageCwd ?? cwd ? `  (cwd ${storageCwd ?? cwd})` : ""}`);
      const child = spawn(cmd, args, { env, cwd: storageCwd ?? cwd, shell: false });
      child.stdout?.on("data", (d) => log().append(String(d)));
      child.stderr?.on("data", (d) => log().append(String(d)));
      const failed = new Promise<boolean>((resolve) => {
        child.once("error", () => resolve(true)); // ENOENT: try the next candidate
        child.once("exit", () => resolve(true));
      });
      const up = await Promise.race([waitForHealth(child, START_TIMEOUT_S), failed.then(() => false)]);
      if (up) {
        proc = child;
        return true;
      }
      await kill(child); // never leave a half-started child behind before trying the next candidate
    }
    log().appendLine("No backend could be started. Install it with `pip install loki-axiom`, or set axiom.pythonPath / axiom.serverUrl.");
    void vscode.window
      .showErrorMessage("AXIOM: could not start a backend. Run `pip install loki-axiom` or set axiom.pythonPath.", "Show log")
      .then((c) => c === "Show log" && log().show(true));
    return false;
  });
}

/** Ensure a backend is reachable; auto-start one if configured. Concurrent callers share one start. */
export async function ensureBackend(): Promise<boolean> {
  if (await isBackendUp()) return true;
  if (!cfg().get<boolean>("autoStartBackend", true)) return false;
  starting ??= start().finally(() => {
    starting = undefined;
  });
  return starting;
}

export function stopBackend(): void {
  if (proc) void kill(proc);
  proc = undefined;
}
