// extension.ts — AXIOM VS Code extension entry point: status bar, commands, debounced on-save analysis, live updates.
import { execFile } from "child_process";
import * as path from "path";
import { promisify } from "util";
import * as vscode from "vscode";
import { AxiomClient, type GraphNode } from "./axiomClient";
import { ensureBackend, initBackend, isBackendUp, serverUrl, stopBackend } from "./backend";
import { LiveSocket } from "./live";
import { currentProjectId, setProjectId, withProject } from "./project";
import { PatchFixes } from "./providers/PatchFixes";
import { RiskDecorations } from "./providers/RiskDecorations";
import { AxiomError, breakItems, breakTitle, type BreakResult, debounceByKey, deadDiagnostics, describeError, expandMoves, formatStatus, impactWithFallback, insightsUrl, isInside, normalizePath, pytestCommand, runAllMessage, SaveOrder, SOURCE_GLOB, workingTreeChanges, type Move, searchItems, searchTitle } from "./util";
import { RiskViewProvider } from "./views/RiskViewProvider";

const SUPPORTED = ["python", "javascript", "javascriptreact", "typescript", "typescriptreact", "go", "c", "cpp", "java", "rust"];

let client: AxiomClient;
let statusBar: vscode.StatusBarItem;
let decorations: RiskDecorations;
let live: LiveSocket;
let riskView: RiskViewProvider;
let nodes: GraphNode[] = [];
let deadDiag: vscode.DiagnosticCollection;
const execFileP = promisify(execFile);

const cfg = () => vscode.workspace.getConfiguration("axiom");

/** ensureBackend, but tell the user when it fails instead of silently doing nothing. */
async function backendOrWarn(): Promise<boolean> {
  if (await ensureBackend()) return true;
  void vscode.window.showWarningMessage(`AXIOM backend unreachable at ${serverUrl()}`);
  return false;
}

/** Open a dashboard page only if the dashboard answers; otherwise explain how to start it. */
async function openDashboardPage(url: string): Promise<void> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), 1500);
  try {
    await fetch(url, { signal: ctrl.signal });
  } catch {
    void vscode.window.showInformationMessage(`AXIOM: the dashboard is not running at ${url}. Start it from the AXIOM repo with \`cd dashboard && npm run dev\`, or set axiom.dashboardUrl.`);
    return;
  } finally {
    clearTimeout(t);
  }
  try {
    await vscode.env.openExternal(vscode.Uri.parse(url));
  } catch (e) {
    fail("AXIOM cannot open the dashboard", e);
  }
}

function fail(prefix: string, e: unknown): void {
  void vscode.window.showErrorMessage(`${prefix}: ${describeError(e)}`);
}

function setNodes(next: GraphNode[]): void {
  nodes = next;
  decorations.apply(next);
}

async function refreshDecorations(context: vscode.ExtensionContext): Promise<void> {
  try {
    setNodes((await client.getGraph(currentProjectId(context))).nodes);
  } catch {
    // No graph yet, backend down or unauthorized: leave gutters as they are; commands surface real errors.
  }
}

/** Fade dead functions (high/medium confidence) via Unnecessary-tagged hints. */
async function refreshDeadCode(context: vscode.ExtensionContext): Promise<void> {
  try {
    const byFile = new Map<string, vscode.Diagnostic[]>();
    for (const d of deadDiagnostics(await client.getDeadFunctions(currentProjectId(context)))) {
      const diag = new vscode.Diagnostic(new vscode.Range(d.startLine, 0, d.endLine, Number.MAX_SAFE_INTEGER), d.message, vscode.DiagnosticSeverity.Hint);
      diag.tags = [vscode.DiagnosticTag.Unnecessary];
      diag.source = "AXIOM";
      const file = vscode.Uri.file(resolveFile(d.file)).toString();
      byFile.set(file, [...(byFile.get(file) ?? []), diag]);
    }
    deadDiag.clear();
    deadDiag.set([...byFile].map(([uri, ds]) => [vscode.Uri.parse(uri), ds] as [vscode.Uri, vscode.Diagnostic[]]));
  } catch {
    // No graph yet (409), backend down or unauthorized: keep the previous hints; commands surface real errors.
  }
}

async function testsForChanges(context: vscode.ExtensionContext): Promise<void> {
  const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (!root) {
    void vscode.window.showWarningMessage("AXIOM: open a folder first.");
    return;
  }
  try {
    const files = await workingTreeChanges(async (...args) => (await execFileP("git", args, { cwd: root })).stdout);
    if (files.length === 0) {
      void vscode.window.showInformationMessage("AXIOM: no changes against HEAD.");
      return;
    }
    if (!(await backendOrWarn())) return;
    const projectId = currentProjectId(context);
    const mode = cfg().get<"safe" | "fast">("impactMode", "safe");
    const r = await impactWithFallback((base) => client.getImpact(projectId, files, base, mode), "HEAD");
    // what fast mode cannot see, or why it fell back to safe
    if (r.mode_note) void vscode.window.showWarningMessage(`AXIOM: ${r.mode_note}`);
    if (r.run_all) {
      void vscode.window.showWarningMessage(`AXIOM: ${runAllMessage(r)}`);
      return;
    }
    if (r.tests.length === 0) {
      void vscode.window.showInformationMessage("AXIOM: no tests are affected by these changes.");
      return;
    }
    const copy = "$(copy) Copy as pytest command";
    const pick = await vscode.window.showQuickPick(
      [{ label: copy, description: `${r.tests.length} tests` }, ...r.tests.map((t) => ({ label: t.node_id, description: t.name, detail: t.file_path }))],
      { title: `Tests affected by current changes (${r.mode ?? "safe"} mode)`, matchOnDescription: true },
    );
    if (!pick) return;
    if (pick.label === copy) {
      await vscode.env.clipboard.writeText(pytestCommand(r.tests.map((t) => t.node_id)));
      void vscode.window.showInformationMessage("AXIOM: pytest command copied.");
    } else await openAt(r.tests.find((t) => t.node_id === pick.label)?.file_path ?? "", 1);
  } catch (e) {
    fail("AXIOM test impact failed", e);
  }
}

async function searchCode(context: vscode.ExtensionContext): Promise<void> {
  const query = await vscode.window.showInputBox({ prompt: "Describe the code you are looking for", ignoreFocusOut: true });
  if (!query?.trim()) return;
  try {
    if (!(await backendOrWarn())) return;
    const r = await client.searchCode(currentProjectId(context), query.trim().slice(0, 500));
    if (r.results.length === 0) {
      void vscode.window.showInformationMessage("AXIOM: nothing found. Scan the workspace first if you have not.");
      return;
    }
    const pick = await vscode.window.showQuickPick(
      searchItems(r),
      { title: searchTitle(r), matchOnDescription: true },
    );
    if (pick) await openAt(pick.hit.file_path, pick.hit.start_line);
  } catch (e) {
    fail("AXIOM search failed", e);
  }
}

async function refreshStatus(context: vscode.ExtensionContext): Promise<void> {
  try {
    const h = await client.health();
    statusBar.text = `$(pulse) AXIOM: ${h.status}`;
    statusBar.tooltip = `AXIOM v${h.version} | eBPF ${h.ebpf_available ? "on" : "off"}`;
    try {
      const s = await client.getHealthScore(currentProjectId(context));
      statusBar.text = `$(pulse) ${formatStatus(s.current_score, s.trend_7d)}`;
      riskView.update({ health: s });
    } catch {
      // No project/score yet or unauthorized: keep the plain status text.
    }
  } catch {
    statusBar.text = "$(warning) AXIOM: offline";
    statusBar.tooltip = "AXIOM backend unreachable. It starts automatically on the next analysis (axiom.autoStartBackend).";
  }
  statusBar.show();
}

function resolveFile(p: string): string {
  const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? "";
  return path.isAbsolute(p) ? p : path.join(root, p);
}

async function openAt(filePath: string, line: number): Promise<void> {
  const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(resolveFile(filePath)));
  const editor = await vscode.window.showTextDocument(doc);
  const pos = new vscode.Position(Math.max(0, line - 1), 0);
  editor.selection = new vscode.Selection(pos, pos);
  editor.revealRange(new vscode.Range(pos, pos), vscode.TextEditorRevealType.InCenter);
}

async function analyzeWorkspace(context: vscode.ExtensionContext): Promise<void> {
  if (!(await backendOrWarn())) return;
  try {
    const { projectId } = await withProject(context, client, (pid) => client.analyzeWorkspace(pid));
    live.start(projectId);
    void vscode.window.setStatusBarMessage("$(sync~spin) AXIOM: workspace analysis started", 4000);
    setTimeout(() => void refreshDecorations(context), 5000); // fallback if the live socket is unavailable
  } catch (e) {
    fail("AXIOM workspace analysis failed", e);
  }
}

/** `auto` (on-save/watcher): never start the backend, and stay silent when there is nothing to analyze. */
async function analyzePath(context: vscode.ExtensionContext, filePath: string, auto = false): Promise<void> {
  const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (auto) {
    if (!root || !isInside(filePath, root) || !(await isBackendUp())) return;
  } else if (!(await backendOrWarn())) return;
  try {
    await withProject(context, client, (pid) => client.analyzeFile(pid, filePath));
    void vscode.window.setStatusBarMessage(`$(check) AXIOM analyzed ${path.basename(filePath)}`, 3000);
    setTimeout(() => void refreshDecorations(context), 2000);
  } catch (e) {
    if (auto && e instanceof AxiomError && e.status === 400) return;
    fail("AXIOM analysis failed", e);
  }
}

const saveOrder = new SaveOrder();
let saveFailureShown = false;

/** Send a saved file and show what comes back, unless a newer save of it is already on the way. */
async function analyzeSaved(context: vscode.ExtensionContext, filePath: string): Promise<void> {
  const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (!root || !isInside(filePath, root)) return;
  const version = saveOrder.send(filePath);
  try {
    const { result } = await withProject(context, client, (pid) => client.analyzeSave(pid, filePath, version));
    saveFailureShown = false;
    if (!saveOrder.isLatest(filePath, result.version)) return;
    if (result.failed) {
      void vscode.window.setStatusBarMessage(`$(warning) AXIOM could not parse ${path.basename(filePath)}`, 3000);
      return;
    }
    nodes = decorations.update(filePath, result);
    riskView.update({ nodes });
    void vscode.window.setStatusBarMessage(`$(check) AXIOM analyzed ${path.basename(filePath)}`, 3000);
  } catch (e) {
    // one message per outage, not one per save
    if (!saveFailureShown) fail("AXIOM could not analyze the saved file", e);
    saveFailureShown = true;
  }
}

/** Deleted/renamed files: re-analyze old paths (backend drops their functions) and new paths; directories expand via the known file list. */
function onFilesMoved(context: vscode.ExtensionContext, moves: Move[], schedule: (key: string, run: () => Promise<void>) => void): void {
  const known = decorations.knownFiles().map(resolveFile);
  const { gone, added, workspace } = expandMoves(moves.map((m) => ({ from: m.from, to: m.to })), known);
  if (workspace) void analyzeWorkspace(context);
  for (const f of [...gone, ...added]) schedule(f, () => analyzePath(context, f, true));
}

/** Innermost analyzed function containing a 1-based line. */
function functionAt(doc: vscode.TextDocument, line: number): GraphNode | undefined {
  return decorations
    .matchNodes(doc)
    .filter((n) => line >= n.start_line && line <= n.end_line)
    .sort((a, b) => a.end_line - a.start_line - (b.end_line - b.start_line))[0];
}

/** The analyzed function at the cursor; says why when there is none. */
function functionAtCursor(): GraphNode | undefined {
  const editor = vscode.window.activeTextEditor;
  if (!editor) {
    void vscode.window.showWarningMessage("AXIOM: open a source file and place the cursor in a function.");
    return undefined;
  }
  const target = functionAt(editor.document, editor.selection.active.line + 1);
  if (!target) void vscode.window.showInformationMessage("AXIOM: no analyzed function at the cursor. Run 'AXIOM: Analyze Current File' first.");
  return target;
}

async function breakFunction(context: vscode.ExtensionContext): Promise<void> {
  const target = functionAtCursor();
  if (!target) return;
  try {
    if (!(await backendOrWarn())) return;
    const result = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `AXIOM: breaking ${target.label} in a copy` }, async (progress) => {
      const id = await client.breakFunction(currentProjectId(context), target.id);
      for (;;) {
        const job = await client.getJob(id);
        if (job.status === "done") return job.result as BreakResult;
        if (job.status === "failed") throw new Error(job.error ?? "the run failed");
        progress.report({ message: (job.result as { progress?: string } | null)?.progress });
        await new Promise((r) => setTimeout(r, 700));
      }
    });
    const pick = await vscode.window.showQuickPick(breakItems(result), { title: breakTitle(target.label, result), matchOnDescription: true });
    if (pick?.row) await openAt(pick.row.file, pick.row.line);
  } catch (e) {
    fail("AXIOM could not break the function", e);
  }
}

async function showBlastRadius(context: vscode.ExtensionContext): Promise<void> {
  const target = functionAtCursor();
  if (!target) return;
  try {
    if (!(await backendOrWarn())) return;
    const analysis = await client.analyzeFunction(currentProjectId(context), target.id);
    if (analysis.blast_radius.length === 0) {
      void vscode.window.showInformationMessage(`AXIOM: nothing else breaks if ${target.label} fails.`);
      return;
    }
    const byId = new Map(nodes.map((n) => [n.id, n]));
    const items = analysis.blast_radius.map((b) => ({
      label: b.function_name,
      description: `risk ${b.risk_score.toFixed(2)} | ${b.failure_path.join(" > ")}`,
      detail: b.failure_reason,
      entry: b,
    }));
    const pick = await vscode.window.showQuickPick(items, { title: `Blast radius of ${target.label}`, matchOnDescription: true, matchOnDetail: true });
    if (!pick) return;
    const hit = byId.get(pick.entry.function_id);
    await openAt(hit?.file_path ?? pick.entry.file_path, hit?.start_line ?? 1);
  } catch (e) {
    fail("AXIOM blast radius failed", e);
  }
}

export function activate(context: vscode.ExtensionContext): void {
  initBackend(context);
  client = new AxiomClient(context);
  decorations = new RiskDecorations(cfg().get<number>("riskThreshold.warning", 0.5), cfg().get<number>("riskThreshold.error", 0.8));
  decorations.register(context);
  const hasRisk = (doc: vscode.TextDocument, line: number) => vscode.languages.getDiagnostics(doc.uri).some((d) => d.range.start.line === line - 1 && d.message.startsWith("AXIOM risk "));
  new PatchFixes(context, client, functionAt, hasRisk).register();
  // dead code is a whole-project pass on the server: let a run of saves end first
  const idle = debounceByKey((_key: string) => void refreshDeadCode(context), 30_000);
  live = new LiveSocket(
    client,
    (fromSave) => {
      void refreshStatus(context);
      if (fromSave) return idle.call("dead"); // the save's reply updates the rest
      void refreshDecorations(context);
      void refreshDeadCode(context);
      void riskView.refresh();
    },
    (error) => void vscode.window.showWarningMessage(`AXIOM analysis failed: ${error}`),
    (message) => void vscode.window.showWarningMessage(message),
  );
  const saves = debounceByKey((_file: string, run: () => Promise<void>) => void run(), 500);
  const schedule = (key: string, run: () => Promise<void>) => saves.call(normalizePath(key), run);
  const saved = debounceByKey((_file: string, fsPath: string) => void analyzeSaved(context, fsPath), 100);
  const watcher = vscode.workspace.createFileSystemWatcher(SOURCE_GLOB, true, true, false);

  riskView = new RiskViewProvider(context, client, setNodes, (pid) => live.start(pid));
  statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  statusBar.command = `${RiskViewProvider.viewType}.focus`;
  deadDiag = vscode.languages.createDiagnosticCollection("axiom-dead-code");

  context.subscriptions.push(
    statusBar,
    deadDiag,
    watcher,
    watcher.onDidDelete((uri) => onFilesMoved(context, [{ from: uri.fsPath }], schedule)),
    vscode.workspace.onDidDeleteFiles((e) => onFilesMoved(context, e.files.map((u) => ({ from: u.fsPath })), schedule)),
    vscode.workspace.onDidRenameFiles((e) => onFilesMoved(context, e.files.map((f) => ({ from: f.oldUri.fsPath, to: f.newUri.fsPath })), schedule)),
    { dispose: () => (live.stop(), saves.dispose(), saved.dispose(), idle.dispose()) },
    vscode.window.registerWebviewViewProvider(RiskViewProvider.viewType, riskView),
    vscode.window.onDidChangeActiveTextEditor((editor) => editor && decorations.applyToEditor(editor)),
    vscode.commands.registerCommand("axiom.scanWorkspace", () => {
      riskView.reveal();
      void riskView.scan();
    }),
    vscode.commands.registerCommand("axiom.analyzeFile", () => {
      const doc = vscode.window.activeTextEditor?.document;
      if (doc) void analyzePath(context, doc.fileName);
      else void vscode.window.showWarningMessage("AXIOM: no active file.");
    }),
    vscode.commands.registerCommand("axiom.analyzeWorkspace", () => analyzeWorkspace(context)),
    vscode.commands.registerCommand("axiom.showBlastRadius", () => showBlastRadius(context)),
    vscode.commands.registerCommand("axiom.breakFunction", () => breakFunction(context)),
    vscode.commands.registerCommand("axiom.setToken", async () => {
      const token = await vscode.window.showInputBox({
        prompt: "Paste an AXIOM access token, API key, or the JSON from /auth/local (stores the refresh token too)",
        password: true,
        ignoreFocusOut: true,
      });
      if (!token) return;
      await client.saveToken(token);
      void vscode.window.showInformationMessage("AXIOM token saved.");
      live.start(currentProjectId(context));
      await refreshDecorations(context);
    }),
    vscode.commands.registerCommand("axiom.setProject", async () => {
      const id = await vscode.window.showInputBox({ prompt: "AXIOM project id", value: currentProjectId(context), ignoreFocusOut: true });
      if (!id) return;
      await setProjectId(context, id);
      live.start(id);
      await refreshDecorations(context);
    }),
    vscode.commands.registerCommand("axiom.openDashboard", () => openDashboardPage(cfg().get<string>("dashboardUrl", "http://localhost:5173"))),
    vscode.commands.registerCommand("axiom.showInsights", () => openDashboardPage(insightsUrl(cfg().get<string>("dashboardUrl", "http://localhost:5173")))),
    vscode.commands.registerCommand("axiom.testsForChanges", () => testsForChanges(context)),
    vscode.commands.registerCommand("axiom.searchCode", () => searchCode(context)),
    vscode.workspace.onDidSaveTextDocument((doc) => {
      if (cfg().get<boolean>("autoAnalyzeOnSave", true) && SUPPORTED.includes(doc.languageId)) saved.call(normalizePath(doc.fileName), doc.fileName);
    }),
  );

  void refreshStatus(context);
  void refreshDecorations(context);
  void refreshDeadCode(context);
  live.start(currentProjectId(context));
}

export function deactivate(): void {
  stopBackend();
}
