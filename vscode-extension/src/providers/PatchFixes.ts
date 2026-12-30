// PatchFixes.ts — quick fixes for Python: preview an AXIOM patch as a diff and apply it only if verified and fresh.
import * as vscode from "vscode";
import type { AxiomClient, GraphNode } from "../axiomClient";
import { isBackendUp } from "../backend";
import { applyUnifiedDiff, fixLabel, isStale, selectPatches, type Patch } from "../patches";
import { currentProjectId, withProject } from "../project";
import { describeError, isInside } from "../util";

const SCHEME = "axiom-patch";
// A fetch scans the file (and may run a local LLM), so reuse results until save, close or expiry.
const TTL_MS = 60_000;

interface Fetched {
  text: string;
  projectId: string;
  patches: Patch[];
}

interface Entry {
  at: number;
  text: string;
  result: Promise<Fetched>;
  done?: Fetched;
}

/** Innermost analyzed function containing a 1-based line. */
export type FunctionAt = (doc: vscode.TextDocument, line: number) => GraphNode | undefined;

export class PatchFixes implements vscode.CodeActionProvider, vscode.TextDocumentContentProvider {
  private readonly cache = new Map<string, Entry>();
  private readonly previews = new Map<string, string>();

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly client: AxiomClient,
    private readonly functionAt: FunctionAt,
    private readonly hasRisk: (doc: vscode.TextDocument, line: number) => boolean,
  ) {}

  register(): void {
    this.context.subscriptions.push(
      vscode.languages.registerCodeActionsProvider({ language: "python", scheme: "file" }, this, { providedCodeActionKinds: [vscode.CodeActionKind.QuickFix] }),
      vscode.workspace.registerTextDocumentContentProvider(SCHEME, this),
      vscode.workspace.onDidSaveTextDocument((doc) => this.cache.delete(doc.uri.toString())),
      vscode.workspace.onDidCloseTextDocument((doc) => {
        this.cache.delete(doc.uri.toString());
        this.previews.delete(doc.uri.toString());
      }),
      vscode.commands.registerCommand("axiom.fixFunction", () => this.fixFunction()),
      vscode.commands.registerCommand("axiom.previewFix", (uri: vscode.Uri, projectId: string, patchId: string) => this.preview(uri, projectId, patchId)),
      vscode.commands.registerCommand("axiom.findFix", (uri: vscode.Uri, line: number) => this.findFix(uri, line)),
    );
  }

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.previews.get(uri.toString()) ?? "";
  }

  /** Never calls the backend unless the user explicitly asked for actions (VS Code also asks on every cursor move). */
  async provideCodeActions(doc: vscode.TextDocument, range: vscode.Range, context: vscode.CodeActionContext): Promise<vscode.CodeAction[]> {
    const line = range.start.line + 1;
    if (!this.hasRisk(doc, line) || !this.inWorkspace(doc) || doc.isDirty) return [];
    const entry = this.cache.get(doc.uri.toString());
    let fetched = entry && entry.text === doc.getText() && Date.now() - entry.at < TTL_MS ? entry.done : undefined;
    if (!fetched) {
      if (context.triggerKind !== vscode.CodeActionTriggerKind.Invoke) {
        return [this.action("AXIOM: Find fixes for this line", "axiom.findFix", [doc.uri, line])];
      }
      try {
        // Never start the backend or create a project from the light bulb.
        if (!(await isBackendUp())) return [];
        fetched = await this.fetch(doc, currentProjectId(this.context));
      } catch (e) {
        void vscode.window.setStatusBarMessage(`$(warning) AXIOM fixes unavailable: ${describeError(e)}`, 5000);
        return [];
      }
    }
    const { projectId, patches } = fetched;
    return selectPatches(patches, line, this.riskSpan(doc, line)).map((p) => this.action(fixLabel(p), "axiom.previewFix", [doc.uri, projectId, p.patch_id]));
  }

  /** A real file under the workspace folder: the only thing sent to the backend. */
  private inWorkspace(doc: vscode.TextDocument): boolean {
    const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
    return doc.uri.scheme === "file" && !!root && isInside(doc.fileName, root);
  }

  private action(title: string, command: string, args: unknown[]): vscode.CodeAction {
    const action = new vscode.CodeAction(title, vscode.CodeActionKind.QuickFix);
    action.command = { command, title, arguments: args };
    return action;
  }

  /** The risk diagnostic sits on a function's first line and speaks for the whole function. */
  private riskSpan(doc: vscode.TextDocument, line: number): GraphNode | undefined {
    const fn = this.functionAt(doc, line);
    return fn?.start_line === line ? fn : undefined;
  }

  /** Patches for the document as it is now; concurrent and repeated requests share one call. */
  private fetch(doc: vscode.TextDocument, projectId: string): Promise<Fetched> {
    const key = doc.uri.toString();
    const text = doc.getText();
    const hit = this.cache.get(key);
    if (hit && hit.text === text && Date.now() - hit.at < TTL_MS) return hit.result;
    const result = this.client.generatePatches(projectId, doc.fileName).then((patches) => ({ text, projectId, patches }));
    const entry: Entry = { at: Date.now(), text, result };
    this.cache.set(key, entry);
    result.then(
      (done) => (entry.done = done),
      () => this.cache.get(key) === entry && this.cache.delete(key), // the caller reports the error
    );
    return result;
  }

  private async findFix(uri: vscode.Uri, line: number): Promise<void> {
    try {
      const doc = await vscode.workspace.openTextDocument(uri);
      await this.offer(doc, line, this.riskSpan(doc, line));
    } catch (e) {
      void vscode.window.showErrorMessage(`AXIOM fix failed: ${describeError(e)}`);
    }
  }

  private async fixFunction(): Promise<void> {
    const editor = vscode.window.activeTextEditor;
    if (!editor || editor.document.languageId !== "python") {
      void vscode.window.showWarningMessage("AXIOM: open a Python file and place the cursor in a function.");
      return;
    }
    const line = editor.selection.active.line + 1;
    await this.offer(editor.document, line, this.functionAt(editor.document, line));
  }

  /** Explicit request: fetch fresh, let the user pick among the fixes, preview it. */
  private async offer(doc: vscode.TextDocument, line: number, span: GraphNode | undefined): Promise<void> {
    if (!this.inWorkspace(doc)) {
      void vscode.window.showWarningMessage("AXIOM: fixes are only available for files in the workspace folder.");
      return;
    }
    if (doc.isDirty) {
      void vscode.window.showWarningMessage("AXIOM: save the file first; fixes are made from the saved file.");
      return;
    }
    try {
      const { result } = await withProject(this.context, this.client, (pid) => {
        this.cache.delete(doc.uri.toString()); // always fresh, and retried after a stale-project 404
        return this.fetch(doc, pid);
      });
      const found = selectPatches(result.patches, line, span);
      if (found.length === 0) {
        void vscode.window.showInformationMessage("AXIOM: no fix available here.");
        return;
      }
      const items = found.map((p) => ({ label: fixLabel(p), description: `line ${p.line}`, detail: p.description ?? undefined, id: p.patch_id }));
      const pick = items.length === 1 ? items[0] : await vscode.window.showQuickPick(items, { title: "AXIOM fixes" });
      if (pick) await this.preview(doc.uri, result.projectId, pick.id);
    } catch (e) {
      void vscode.window.showErrorMessage(`AXIOM fix failed: ${describeError(e)}`);
    }
  }

  /** Show the diff; for verified patches, confirm and apply. */
  private async preview(uri: vscode.Uri, projectId: string, patchId: string): Promise<void> {
    // Any extension can run this command: trust only ids, and take `verified` and `diff` from our own fetch.
    const fetched = this.cache.get(uri.toString())?.done;
    const patch = fetched?.projectId === projectId ? fetched.patches.find((p) => p.patch_id === patchId) : undefined;
    if (!fetched || !patch) {
      void vscode.window.showWarningMessage("AXIOM: that fix is no longer current. Re-run it.");
      return;
    }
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
