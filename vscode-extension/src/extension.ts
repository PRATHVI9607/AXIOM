// extension.ts — AXIOM VS Code extension entry point: status bar, commands, debounced on-save analysis, live updates.
import * as path from "path";
import * as vscode from "vscode";
import { AxiomClient, type GraphNode } from "./axiomClient";
import { ensureBackend, stopBackend } from "./backend";
import { LiveSocket } from "./live";
import { currentProjectId, withProject } from "./project";
import { RiskDecorations } from "./providers/RiskDecorations";
import { debounceByKey, describeError, expandMoves, formatStatus, normalizePath, SOURCE_GLOB, type Move } from "./util";
import { RiskViewProvider } from "./views/RiskViewProvider";

const SUPPORTED = ["python", "javascript", "typescript", "go", "cpp"];

let client: AxiomClient;
let statusBar: vscode.StatusBarItem;
let decorations: RiskDecorations;
let live: LiveSocket;
let nodes: GraphNode[] = [];

const cfg = () => vscode.workspace.getConfiguration("axiom");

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

async function refreshStatus(context: vscode.ExtensionContext): Promise<void> {
  try {
    const h = await client.health();
    statusBar.text = `$(pulse) AXIOM: ${h.status}`;
    statusBar.tooltip = `AXIOM v${h.version} | eBPF ${h.ebpf_available ? "on" : "off"}`;
    try {
      const s = await client.getHealthScore(currentProjectId(context));
      statusBar.text = `$(pulse) ${formatStatus(s.current_score, s.trend_7d)}`;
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
  if (!(await ensureBackend())) return;
  try {
    const { projectId } = await withProject(context, client, (pid) => client.analyzeWorkspace(pid));
    live.start(projectId);
    void vscode.window.setStatusBarMessage("$(sync~spin) AXIOM: workspace analysis started", 4000);
    setTimeout(() => void refreshDecorations(context), 5000); // fallback if the live socket is unavailable
  } catch (e) {
    fail("AXIOM workspace analysis failed", e);
  }
}

async function analyzePath(context: vscode.ExtensionContext, filePath: string): Promise<void> {
  if (!(await ensureBackend())) return;
  try {
    await withProject(context, client, (pid) => client.analyzeFile(pid, filePath));
    void vscode.window.setStatusBarMessage(`$(check) AXIOM analyzed ${path.basename(filePath)}`, 3000);
    setTimeout(() => void refreshDecorations(context), 2000);
  } catch (e) {
    fail("AXIOM analysis failed", e);
  }
}

/** Deleted/renamed files: re-analyze old paths (backend drops their functions) and new paths; directories expand via the known file list. */
function onFilesMoved(context: vscode.ExtensionContext, moves: Move[], schedule: (key: string, run: () => Promise<void>) => void): void {
  const known = decorations.knownFiles().map(resolveFile);
  const { gone, added, workspace } = expandMoves(moves.map((m) => ({ from: m.from, to: m.to })), known);
  if (workspace) void analyzeWorkspace(context);
  for (const f of [...gone, ...added]) schedule(f, () => analyzePath(context, f));
}

async function showBlastRadius(context: vscode.ExtensionContext): Promise<void> {
  const editor = vscode.window.activeTextEditor;
  if (!editor) {
    void vscode.window.showWarningMessage("AXIOM: open a source file and place the cursor in a function.");
    return;
  }
  const line = editor.selection.active.line + 1;
  // Innermost function containing the cursor.
  const target = decorations
    .matchNodes(editor.document)
    .filter((n) => line >= n.start_line && line <= n.end_line)
    .sort((a, b) => a.end_line - a.start_line - (b.end_line - b.start_line))[0];
  if (!target) {
    void vscode.window.showInformationMessage("AXIOM: no analyzed function at the cursor. Run 'AXIOM: Analyze Current File' first.");
    return;
  }
  try {
    if (!(await ensureBackend())) return;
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
  client = new AxiomClient(context);
  decorations = new RiskDecorations(cfg().get<number>("riskThreshold.warning", 0.5), cfg().get<number>("riskThreshold.error", 0.8));
  decorations.register(context);
  live = new LiveSocket(
    client,
    () => (void refreshDecorations(context), void refreshStatus(context)),
    (error) => void vscode.window.showWarningMessage(`AXIOM analysis failed: ${error}`),
  );
  const saves = debounceByKey((_file: string, run: () => Promise<void>) => void run(), 500);
  const schedule = (key: string, run: () => Promise<void>) => saves.call(normalizePath(key), run);
  const watcher = vscode.workspace.createFileSystemWatcher(SOURCE_GLOB, true, true, false);

  const riskView = new RiskViewProvider(context, client, setNodes, (pid) => live.start(pid));
  statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
  statusBar.command = "axiom.openDashboard";

  context.subscriptions.push(
    statusBar,
    watcher,
    watcher.onDidDelete((uri) => onFilesMoved(context, [{ from: uri.fsPath }], schedule)),
    vscode.workspace.onDidDeleteFiles((e) => onFilesMoved(context, e.files.map((u) => ({ from: u.fsPath })), schedule)),
    vscode.workspace.onDidRenameFiles((e) => onFilesMoved(context, e.files.map((f) => ({ from: f.oldUri.fsPath, to: f.newUri.fsPath })), schedule)),
    { dispose: () => (live.stop(), saves.dispose()) },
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
      await cfg().update("projectId", id, vscode.ConfigurationTarget.Workspace);
      live.start(id);
      await refreshDecorations(context);
    }),
    vscode.commands.registerCommand("axiom.openDashboard", () => {
      const url = cfg().get<string>("dashboardUrl", "http://localhost:5173");
      void vscode.env.openExternal(vscode.Uri.parse(url));
    }),
    vscode.workspace.onDidSaveTextDocument((doc) => {
      if (cfg().get<boolean>("autoAnalyzeOnSave", true) && SUPPORTED.includes(doc.languageId)) schedule(doc.fileName, () => analyzePath(context, doc.fileName));
    }),
  );

  void refreshStatus(context);
  void refreshDecorations(context);
  live.start(currentProjectId(context));
}

export function deactivate(): void {
  stopBackend();
}
