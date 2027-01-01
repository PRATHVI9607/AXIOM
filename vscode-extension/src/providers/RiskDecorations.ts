// RiskDecorations.ts — gutter risk dots, hover cards, and Problems-panel diagnostics for graph nodes.
import * as vscode from "vscode";
import type { GraphNode } from "../axiomClient";
import { bestMatch, normalizePath, riskBand, riskMessage, type SaveReport } from "../util";

function dot(color: string): vscode.TextEditorDecorationType {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14"><circle cx="7" cy="7" r="5" fill="${color}"/></svg>`;
  return vscode.window.createTextEditorDecorationType({
    gutterIconPath: vscode.Uri.parse(`data:image/svg+xml;base64,${Buffer.from(svg).toString("base64")}`),
    gutterIconSize: "contain",
  });
}

function firstLine(n: GraphNode): vscode.Range {
  const line = Math.max(0, n.start_line - 1);
  return new vscode.Range(line, 0, line, 0);
}

export class RiskDecorations {
  private readonly dots = { low: dot("#22c55e"), med: dot("#eab308"), high: dot("#ef4444") };
  private readonly diagnostics = vscode.languages.createDiagnosticCollection("axiom");
  private byFile = new Map<string, GraphNode[]>();

  constructor(
    private readonly warn: number,
    private readonly err: number,
  ) {}

  register(context: vscode.ExtensionContext): void {
    context.subscriptions.push(
      this.diagnostics,
      this.dots.low,
      this.dots.med,
      this.dots.high,
      vscode.languages.registerHoverProvider("*", { provideHover: (doc, pos) => this.hover(doc, pos) }),
    );
  }

  /** Replace the node set and repaint every visible editor. */
  apply(nodes: GraphNode[]): void {
    this.byFile.clear();
    for (const n of nodes) {
      const key = normalizePath(n.file_path);
      const list = this.byFile.get(key);
      if (list) list.push(n);
      else this.byFile.set(key, [n]);
    }
    this.repaint();
  }

  /** Take a save's report for the file at `filePath` without refetching the graph. */
  update(filePath: string, report: SaveReport): GraphNode[] {
    const key = bestMatch(filePath, this.byFile.keys()) ?? normalizePath(filePath);
    const old = new Map((this.byFile.get(key) ?? []).map((n) => [n.id, n]));
    const language = old.values().next().value?.language ?? "";
    this.byFile.set(key, report.functions.map((f) => ({ ...f, file_path: old.get(f.id)?.file_path ?? filePath, language })));
    const moved = new Map(report.risk_changes.map((c) => [c.id, c.risk_score]));
    for (const list of this.byFile.values()) for (const n of list) n.risk_score = moved.get(n.id) ?? n.risk_score;
    this.repaint();
    return [...this.byFile.values()].flat();
  }

  private repaint(): void {
    // also the files that are no longer in front: their problems stay listed
    this.diagnostics.forEach((uri) => this.diagnose(uri));
    for (const editor of vscode.window.visibleTextEditors) this.applyToEditor(editor);
  }

  applyToEditor(editor: vscode.TextEditor): void {
    const ranges = { low: [] as vscode.Range[], med: [] as vscode.Range[], high: [] as vscode.Range[] };
    for (const n of this.matchNodes(editor.document)) ranges[riskBand(n.risk_score)].push(firstLine(n));
    for (const band of ["low", "med", "high"] as const) editor.setDecorations(this.dots[band], ranges[band]);
    this.diagnose(editor.document.uri);
  }

  private diagnose(uri: vscode.Uri): void {
    const { Error, Warning, Information } = vscode.DiagnosticSeverity;
    const diags: vscode.Diagnostic[] = [];
    for (const n of this.nodesOf(uri)) {
      const message = riskMessage(n, this.warn);
      const sev = n.risk_score >= this.err ? Error : n.risk_score >= this.warn ? Warning : Information;
      if (message) diags.push(new vscode.Diagnostic(firstLine(n), message, sev));
    }
    this.diagnostics.set(uri, diags);
  }

  /** File paths of the last applied graph (as reported by the backend). */
  knownFiles(): string[] {
    return [...this.byFile.keys()];
  }

  /** Nodes whose file path matches this document on a separator boundary (longest match wins). */
  matchNodes(doc: vscode.TextDocument): GraphNode[] {
    return this.nodesOf(doc.uri);
  }

  private nodesOf(uri: vscode.Uri): GraphNode[] {
    const root = vscode.workspace.getWorkspaceFolder(uri)?.uri.fsPath;
    const key = bestMatch(uri.fsPath, this.byFile.keys(), root);
    return key === undefined ? [] : (this.byFile.get(key) ?? []);
  }

  private hover(doc: vscode.TextDocument, pos: vscode.Position): vscode.Hover | undefined {
    const hit = this.matchNodes(doc).find((n) => pos.line + 1 >= n.start_line && pos.line + 1 <= n.end_line);
    if (!hit) return undefined;
    return new vscode.Hover(new vscode.MarkdownString(`**AXIOM** \`${hit.label}\`\n\nRisk score: **${hit.risk_score.toFixed(2)}**`));
  }
}
