// RiskDecorations.ts — gutter risk dots, hover cards, and Problems-panel diagnostics for graph nodes.
import * as vscode from "vscode";
import type { GraphNode } from "../axiomClient";
import { bestMatch, normalizePath, riskBand } from "../util";

function dot(color: string): vscode.TextEditorDecorationType {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14"><circle cx="7" cy="7" r="5" fill="${color}"/></svg>`;
  return vscode.window.createTextEditorDecorationType({
    gutterIconPath: vscode.Uri.parse(`data:image/svg+xml;base64,${Buffer.from(svg).toString("base64")}`),
    gutterIconSize: "contain",
  });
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
    for (const editor of vscode.window.visibleTextEditors) this.applyToEditor(editor);
  }

  applyToEditor(editor: vscode.TextEditor): void {
    const ranges = { low: [] as vscode.Range[], med: [] as vscode.Range[], high: [] as vscode.Range[] };
    const diags: vscode.Diagnostic[] = [];
    for (const n of this.matchNodes(editor.document)) {
      const line = Math.max(0, n.start_line - 1);
      const range = new vscode.Range(line, 0, line, 0);
      ranges[riskBand(n.risk_score)].push(range);
      if (n.risk_score >= this.warn) {
        const sev = n.risk_score >= this.err ? vscode.DiagnosticSeverity.Error : vscode.DiagnosticSeverity.Warning;
        diags.push(new vscode.Diagnostic(range, `AXIOM risk ${n.risk_score.toFixed(2)}: ${n.label}`, sev));
      }
    }
    for (const band of ["low", "med", "high"] as const) editor.setDecorations(this.dots[band], ranges[band]);
    this.diagnostics.set(editor.document.uri, diags);
  }

  /** File paths of the last applied graph (as reported by the backend). */
  knownFiles(): string[] {
    return [...this.byFile.keys()];
  }

  /** Nodes whose file path matches this document on a separator boundary (longest match wins). */
  matchNodes(doc: vscode.TextDocument): GraphNode[] {
    const root = vscode.workspace.getWorkspaceFolder(doc.uri)?.uri.fsPath;
    const key = bestMatch(doc.fileName, this.byFile.keys(), root);
    return key === undefined ? [] : (this.byFile.get(key) ?? []);
  }

  private hover(doc: vscode.TextDocument, pos: vscode.Position): vscode.Hover | undefined {
    const hit = this.matchNodes(doc).find((n) => pos.line + 1 >= n.start_line && pos.line + 1 <= n.end_line);
    if (!hit) return undefined;
    return new vscode.Hover(new vscode.MarkdownString(`**AXIOM** \`${hit.label}\`\n\nRisk score: **${hit.risk_score.toFixed(2)}**`));
  }
}
