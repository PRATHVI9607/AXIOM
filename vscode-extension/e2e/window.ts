// window.ts — what the specs share: an isolated VS Code window on a fresh git repository, and how a user drives it.
import { execFileSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { delimiter, dirname, join, resolve } from "node:path";
import { _electron, expect, type ElectronApplication, type Frame, type Locator, type Page, type TestInfo } from "@playwright/test";

const REPO = resolve(__dirname, "..", "..");
export const PYTHON = (): string => process.env.AXIOM_E2E_PYTHON as string;

const FILES: Record<string, string> = {
  "pkg/__init__.py": "",
  "pkg/prices.py":
    "def net(x):\n    return x * 2\n\n\ndef gross(x):\n    return net(x) + 1\n\n\ndef invoice(x):\n    return gross(x) * 3\n\n\ndef _forgotten():\n    return 0\n",
  "pkg/db.py":
    "import sqlite3\n\n\ndef find(path, name):\n    cur = sqlite3.connect(path).cursor()\n    cur.execute(\"SELECT * FROM users WHERE name = '%s'\" % name)\n    return cur.fetchall()\n",
  "pkg/old.py": "def legacy(x):\n    return x\n",
  "tests/__init__.py": "",
  "tests/test_prices.py": "from pkg.prices import invoice\n\n\ndef test_invoice():\n    assert invoice(1) == 9\n",
  "tests/test_db.py": "from pkg.db import find\n\n\ndef test_find():\n    assert find\n",
  ".gitignore": ".axiom/\n__pycache__/\n",
};

export async function freePort(): Promise<number> {
  return new Promise((done) => {
    const s = createServer().listen(0, "127.0.0.1", () => {
      const { port } = s.address() as AddressInfo;
      s.close(() => done(port));
    });
  });
}

/** What a backend of these specs runs with: nothing of the user's, and no network. */
export function backendEnv(tmp: string): Record<string, string> {
  return {
    ...cleanEnv(),
    HOME: tmp,
    PATH: [join(tmp, "bin"), process.env.PATH].join(delimiter),
    PYTHONPATH: REPO,
    CHROMA_URL: "",
    AXIOM_CACHE_DIR: join(tmp, "cache"),
    AXIOM_AIR_GAPPED: "true",
    AXIOM_EMBED_PROVIDER: "local",
    AXIOM_HOST: "127.0.0.1",
  };
}

/** The environment without what the VS Code running this suite (if any) put there, or the user's AXIOM settings. */
function cleanEnv(): Record<string, string> {
  const drop = /^(VSCODE|ELECTRON|AXIOM|DATABASE|CHROMA)_|^XDG_(CONFIG|CACHE|DATA|STATE)_HOME$/;
  return Object.fromEntries(Object.entries(process.env).filter((e): e is [string, string] => e[1] !== undefined && !drop.test(e[0])));
}

export async function isUp(url: string): Promise<boolean> {
  return fetch(`${url}/health`).then((r) => r.ok, () => false);
}

export class Window {
  private constructor(
    readonly tmp: string,
    readonly app: ElectronApplication,
    readonly page: Page,
  ) {}

  get root(): string {
    return join(this.tmp, "shop");
  }

  /** A temporary home with the repository, `git commit`ted, and a browser that only writes down what it was asked to open. */
  static prepare(): string {
    const tmp = mkdtempSync(join(tmpdir(), "axiom-vscode-"));
    const root = join(tmp, "shop");
    for (const [name, text] of Object.entries(FILES)) {
      mkdirSync(dirname(join(root, name)), { recursive: true });
      writeFileSync(join(root, name), text);
    }
    const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=e2e", "-c", "user.email=e2e@example.com", ...args], { cwd: root });
    git("init", "-q");
    git("add", "-A");
    git("commit", "-qm", "fixture");
    mkdirSync(join(tmp, "bin"));
    writeFileSync(join(tmp, "bin", "xdg-open"), `#!/bin/sh\necho "$1" >> "${join(tmp, "opened")}"\n`);
    chmodSync(join(tmp, "bin", "xdg-open"), 0o755);
    return tmp;
  }

  static async open(tmp: string, settings: Record<string, unknown>): Promise<Window> {
    const user = join(tmp, "user");
    mkdirSync(join(user, "User"), { recursive: true });
    writeFileSync(
      join(user, "User", "settings.json"),
      JSON.stringify({
        "window.dialogStyle": "custom", // a native dialog is outside the page
        "workbench.startupEditor": "none",
        "workbench.secondarySideBar.defaultVisibility": "hidden",
        "chat.disableAIFeatures": true,
        "telemetry.telemetryLevel": "off",
        "update.mode": "none",
        "extensions.autoUpdate": false,
        "extensions.autoCheckUpdates": false,
        "extensions.ignoreRecommendations": true,
        "git.openRepositoryInParentFolders": "never",
        "editor.minimap.enabled": false,
        "files.hotExit": "off",
        "files.simpleDialog.enable": true,
        ...settings,
      }),
    );
    const [executablePath, ...app] = JSON.parse(process.env.AXIOM_E2E_VSCODE_CMD as string) as string[];
    // CI gives a virtual display; elsewhere stay off the screen of whoever runs this
    const display = process.env.CI || process.env.AXIOM_E2E_HEADED ? [] : ["--ozone-platform=headless"];
    const electron = await _electron.launch({
      executablePath,
      args: [
        ...display,
        ...app,
        `--user-data-dir=${user}`,
        `--extensions-dir=${process.env.AXIOM_E2E_EXTENSIONS}`,
        "--no-sandbox",
        "--disable-gpu",
        "--disable-workspace-trust",
        "--skip-welcome",
        "--skip-release-notes",
        "--password-store=basic", // never the user's keyring
        join(tmp, "shop"),
      ],
      env: backendEnv(tmp),
    });
    const page = await electron.firstWindow();
    page.setDefaultTimeout(10_000);
    await page.locator(".monaco-workbench").waitFor({ timeout: 30_000 });
    // the size of a laptop screen: in the small default window the side bar hides icons in a menu
    await electron.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setBounds({ x: 0, y: 0, width: 1400, height: 1100 }));
    return new Window(tmp, electron, page);
  }

  /** Keep a picture of the window for a failed test. */
  async picture(info: TestInfo): Promise<void> {
    if (info.status !== info.expectedStatus) await this.page.screenshot({ path: info.outputPath("window.png") });
  }

  async close(): Promise<void> {
    await this.app.close();
  }

  /** End the window whatever state a failed test left it in (a question may block closing), and delete its folder. */
  async remove(): Promise<void> {
    const force = setTimeout(() => this.app.process().kill("SIGKILL"), 10_000);
    await this.app.close().catch(() => undefined);
    clearTimeout(force);
    rmSync(this.tmp, { recursive: true, force: true });
  }

  read(file: string): string {
    return readFileSync(join(this.root, file), "utf8");
  }

  /** URLs handed to the browser. */
  opened(): string[] {
    const log = join(this.tmp, "opened");
    return existsSync(log) ? readFileSync(log, "utf8").trim().split("\n") : [];
  }

  get input(): Locator {
    return this.page.locator(".quick-input-widget:visible input[type=text], .quick-input-widget:visible input[type=password]").first();
  }
  get rows(): Locator {
    return this.page.locator(".quick-input-list .monaco-list-row");
  }
  get status(): Locator {
    return this.page.locator(".statusbar-item", { hasText: "AXIOM" }).first();
  }

  /** Run a command the way a user does: by its title in the command palette. */
  async command(title: string): Promise<void> {
    await this.page.keyboard.press("F1");
    await this.input.fill(`>${title}`);
    await this.rows.filter({ hasText: title }).first().click();
  }

  /** Open a file with the cursor on a line. */
  async goto(file: string, line: number): Promise<void> {
    await this.page.keyboard.press("Control+P");
    await this.input.fill(`${file}:${line}`);
    // a click names the file; Enter would take whatever the list held before it was filtered
    await this.rows.filter({ hasText: new RegExp(`^${file.split("/").pop()?.replace(".", "\\.")}`) }).first().click();
    await this.at(file, line);
  }

  /** The active editor shows `file` with the cursor on `line`. */
  async at(file: string, line: number): Promise<void> {
    await expect(this.page.locator(".tab.active", { hasText: file.split("/").pop() })).toBeVisible();
    await expect(this.page.locator(".statusbar-item", { hasText: `Ln ${line}, Col` })).toBeVisible();
  }

  toast(text: string | RegExp): Locator {
    return this.page.locator(".notification-toast", { hasText: text });
  }

  async dismissToasts(): Promise<void> {
    await this.command("Notifications: Clear All Notifications");
  }

  /** The AXIOM sidebar's page. */
  async sidebar(): Promise<Frame> {
    if (!(await this.page.locator(".composite.title", { hasText: "AXIOM" }).isVisible())) {
      await this.page.getByRole("tab", { name: "AXIOM", exact: true }).first().click();
    }
    let found: Frame | undefined;
    await expect
      .poll(async () => {
        for (const f of this.page.frames()) if (await f.locator("#scan").count().catch(() => 0)) found = f;
        return found !== undefined;
      })
      .toBe(true);
    return found as Frame;
  }

  /** Rows of the Problems panel that AXIOM made. */
  async problems(): Promise<Locator> {
    const panel = this.page.locator(".markers-panel");
    if (!(await panel.isVisible())) {
      await this.command("Problems: Focus on Problems View");
      // rows outside the list's height do not exist: drag the panel's upper edge up
      const top = (await this.page.locator(".part.panel").boundingBox())?.y ?? 0;
      const edges = await Promise.all((await this.page.locator(".monaco-sash.horizontal").all()).map((e) => e.boundingBox()));
      const edge = edges.filter((e) => e !== null).sort((x, y) => Math.abs(x.y - top) - Math.abs(y.y - top))[0];
      const grip = edge.y + edge.height / 2;
      await this.page.mouse.move(700, grip);
      await this.page.mouse.down();
      await this.page.mouse.move(700, grip - 250, { steps: 5 });
      await this.page.mouse.up();
    }
    return panel.locator(".monaco-list-row", { hasText: "AXIOM risk" });
  }
}
