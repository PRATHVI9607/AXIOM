// install.ts — runs once before the specs: packages the extension and installs the .vsix, as a user would get it.
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { downloadAndUnzipVSCode } from "@vscode/test-electron";
import { findPython } from "../../dashboard/e2e/python";

const EXTENSION = resolve(__dirname, "..");
// Code - OSS as Linux distributions ship it: a shared Electron that runs the app folder.
const OSS = "/usr/lib/code";

/** The installed Code - OSS and its Electron, unless there is none or AXIOM_E2E_VSCODE names a version to download. */
function installed(): string[] | undefined {
  if (process.env.AXIOM_E2E_VSCODE || !existsSync(join(OSS, "code.mjs"))) return undefined;
  const electron = /\/usr\/lib\/electron\d+/.exec(execFileSync("sed", ["-n", "s/^name=\\(electron[0-9]*\\).*/\\/usr\\/lib\\/\\1/p", "/usr/bin/code-oss"]).toString())?.[0];
  return electron && existsSync(electron) ? [join(electron, "electron"), join(OSS, "code.mjs")] : undefined;
}

export default async function install(): Promise<() => void> {
  const tmp = mkdtempSync(join(tmpdir(), "axiom-vscode-"));
  const vscode = installed() ?? [await downloadAndUnzipVSCode(process.env.AXIOM_E2E_VSCODE || "stable")];
  const vsix = join(tmp, "axiom.vsix");
  execFileSync("npx", ["vsce", "package", "--no-dependencies", "--out", vsix], { cwd: EXTENSION, stdio: "pipe" });
  const [exe, ...app] = vscode;
  const cli = app.length ? join(OSS, "out", "cli.js") : join(exe, "..", "resources", "app", "out", "cli.js");
  execFileSync(exe, [cli, "--install-extension", vsix, "--extensions-dir", join(tmp, "extensions"), "--user-data-dir", join(tmp, "install")], {
    env: { ...process.env, ELECTRON_RUN_AS_NODE: "1" },
    stdio: "pipe",
  });
  process.env.AXIOM_E2E_VSCODE_CMD = JSON.stringify(vscode);
  process.env.AXIOM_E2E_EXTENSIONS = join(tmp, "extensions");
  process.env.AXIOM_E2E_PYTHON = findPython(resolve(EXTENSION, ".."));
  return () => rmSync(tmp, { recursive: true, force: true });
}
