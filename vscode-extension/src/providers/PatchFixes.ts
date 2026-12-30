// PatchFixes.ts — quick fixes for Python: preview an AXIOM patch as a diff and apply it only if verified and fresh.
import * as vscode from "vscode";
import type { AxiomClient, GraphNode } from "../axiomClient";
import { isBackendUp } from "../backend";
import { applyUnifiedDiff, fixLabel, isStale, selectPatches, type Patch } from "../patches";
import { currentProjectId, withProject } from "../project";
import { describeError, isInside } from "../util";

const SCHEME = "axiom-patch";
// Every fetch stores new patch rows server-side, so reuse results until save or expiry.
const TTL_MS = 60_000;

interface Fetched {
  text: string;
  projectId: string;
  patches: Patch[];
}

/** Innermost analyzed function containing a 1-based line. */
export type FunctionAt = (doc: vscode.TextDocument, line: number) => GraphNode | undefined;

export class PatchFixes implements vscode.CodeActionProvider, vscode.TextDocumentContentProvider {
  private readonly cache = new Map<string, { at: number; text: string; result: Promise<Fetched> }>();
  private readonly previews = new Map<string, string>();

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly client: AxiomClient,
    private readonly functionAt: FunctionAt,
  ) {}

  register(): void {
    this.context.subscriptions.push(
      vscode.languages.registerCodeActionsProvider({ language: "python", scheme: "file" }, this, { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }),
      vscode.workspace.registerTextDocumentContentProvider(SCHEME, this),
      vscode.workspace.onDidSaveTextDocument((doc) => this.cache.delete(doc.uri.toString())),
      vscode.commands.registerCommand("axiom.fixFunction", () => this.fixFunction()),
      vscode.commands.registerCommand("axiom.previewFix", (uri: vscode.Uri, fetched: Fetched, patch: Patch) => this.preview(uri, fetched, patch)),
    );
  }

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.previews.get(uri.toString()) ?? "";
  }

  async provideCodeActions(doc: vscode.TextDocument, range: vscode.Range): Promise<vscode.CodeAction[]> {
    const line = range.start.line + 1;
    const fn = this.functionAt(doc, line);
    const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    // Passive path: only analyzed functions in a saved workspace file; never start the backend or create a project.
    if (!fn || !root || !isInside(doc.fileName, root) || doc.isDirty) return [];
    try {
      if (!(await isBackendUp())) return [];
      const fetched = await this.fetch(doc, currentProjectId(this.context));
      // The risk diagnostic sits on the function's first line and speaks for the whole function.
      return selectPatches(fetched.patches, line, line === fn.start_line ? fn : undefined).map((p) => {
        const action = new vscode.CodeAction(fixLabel(p), vscode.CodeActionKind.QuickFix);
        action.command = { command: "axiom.previewFix", title: action.title, arguments: [doc.uri, fetched, p] };
        return action;
      });
    } catch (e) {
      void vscode.window.setStatusBarMessage(`$(warning) AXIOM fixes unavailable: ${describeError(e)}`, 5000);
      return [];
    }
  }

  /** Patches for the document as it is now; concurrent and repeated requests share one call. */
  private fetch(doc: vscode.TextDocument, projectId: string): Promise<Fetched> {
    const key = doc.uri.toString();
    const text = doc.getText();
    const hit = this.cache.get(key);
    if (hit && hit.text === text && Date.now() - hit.at < TTL_MS) return hit.result;
    const result = this.client.generatePatches(projectId, doc.fileName).then((patches) => ({ text, projectId, patches }));
    this.cache.set(key, { at: Date.now(), text, result });
    return result;
  }

  private async fixFunction(): Promise<void> {
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.document.languageId !== "python" || editor.document.uri.scheme !== "file") {
      void vscode.window.showWarningMessage("AXIOM: open a Python file and place the cursor in a function.");
      return;
    }
    const doc = editor.document;
    if (doc.isDirty) {
      void vscode.window.showWarningMessage("AXIOM: save the file first; fixes are made from the saved file.");
      return;
    }
    const line = editor.selection.active.line + 1;
    try {
      const { result } = await withProject(this.context, this.client, (pid) => {
        this.cache.delete(doc.uri.toString()); // explicit request: always fresh, and retried after a stale-project 404
        return this.fetch(doc, pid);
      });
      const found = selectPatches(result.patches, line, this.functionAt(doc, line));
      if (found.length === 0) {
        void vscode.window.showInformationMessage("AXIOM: no fix available for this function.");
        return;
      }
      const items = found.map((p) => ({ label: fixLabel(p), description: `line ${p.line}`, detail: p.description ?? undefined, patch: p }));
      const pick = items.length === 1 ? items[0] : await vscode.window.showQuickPick(items, { title: "AXIOM fixes" });
      if (pick) await this.preview(doc.uri, result, pick.patch);
    } catch (e) {
      void vscode.window.showErrorMessage(`AXIOM fix failed: ${describeError(e)}`);
    }
  }

  /** Show the diff; for verified patches, confirm and apply. */
  private async preview(uri: vscode.Uri, fetched: Fetched, patch: Patch): Promise<void> {
    try {
      const doc = await vscode.workspace.openTextDocument(uri);
      if (isStale(doc.getText(), fetched.text)) return this.warnStale();
      const patched = applyUnifiedDiff(fetched.text, patch.diff ?? "");
      if (patched === null) {
        void vscode.window.showErrorMessage("AXIOM: the fix does not match this file (does the server see the same code?). Nothing changed.");
        return;
      }
      const preview = uri.with({ scheme: SCHEME, query: patch.patch_id });
      this.previews.set(preview.toString(), patched);
      await vscode.commands.executeCommand("vscode.diff", uri, preview, `AXIOM fix: ${patch.pattern}${patch.verified ? "" : " (unverified)"}`);
      if (!patch.verified) return; // never apply unverified patches
      const choice = await vscode.window.showInformationMessage(`Apply the AXIOM fix for ${patch.pattern}?`, { modal: true, detail: patch.description ?? undefined }, "Apply", "Reject");
      if (choice === "Reject") await this.client.setPatchStatus(fetched.projectId, patch.patch_id, "reject");
      if (choice !== "Apply") return;
      if (isStale(doc.getText(), fetched.text)) return this.warnStale();
      const edit = new vscode.WorkspaceEdit();
      edit.replace(uri, new vscode.Range(doc.positionAt(0), doc.positionAt(fetched.text.length)), patched);
      if (!(await vscode.workspace.applyEdit(edit))) {
        void vscode.window.showErrorMessage("AXIOM: VS Code could not apply the edit.");
        return;
      }
      try {
        await this.client.setPatchStatus(fetched.projectId, patch.patch_id, "accept");
      } catch (e) {
        void vscode.window.showWarningMessage(`AXIOM: fix applied, but it could not be marked accepted: ${describeError(e)}`);
      }
    } catch (e) {
      void vscode.window.showErrorMessage(`AXIOM fix failed: ${describeError(e)}`);
    }
  }

  private warnStale(): void {
    void vscode.window.showWarningMessage("AXIOM: the file changed since the fix was made. Save it and re-run.");
  }
}
