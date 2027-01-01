// PatchFixes.test.ts — quick-fix provider behaviour against a mocked vscode: on-demand fetch, safe apply, cache.
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as vscode from "vscode";
import type { AxiomClient } from "../axiomClient";
import type { Patch } from "../patches";
import { PatchFixes } from "./PatchFixes";

const h = vi.hoisted(() => ({
  commands: new Map<string, (...args: unknown[]) => Promise<void>>(),
  closed: [] as ((doc: unknown) => void)[],
  doc: undefined as unknown,
  executeCommand: vi.fn(),
  applyEdit: vi.fn(async () => true),
  withProject: vi.fn(async (_c: unknown, _a: unknown, op: (id: string) => Promise<unknown>) => ({ result: await op("proj"), projectId: "proj" })),
  info: vi.fn(async (..._a: unknown[]): Promise<string | undefined> => "Apply"),
  warn: vi.fn(),
  error: vi.fn(),
}));

vi.mock("vscode", () => {
  const disposable = () => ({ dispose: () => undefined });
  return {
    CodeActionKind: { QuickFix: "quickfix" },
    CodeActionTriggerKind: { Invoke: 1, Automatic: 2 },
    CodeAction: class {
      constructor(readonly title: string) {}
    },
    Range: class {},
    WorkspaceEdit: class {
      replace = vi.fn();
    },
    languages: { registerCodeActionsProvider: disposable },
    commands: { registerCommand: (id: string, fn: (...a: unknown[]) => Promise<void>) => h.commands.set(id, fn), executeCommand: h.executeCommand },
    window: { showInformationMessage: h.info, showWarningMessage: h.warn, showErrorMessage: h.error, setStatusBarMessage: vi.fn() },
    workspace: {
      workspaceFolders: [{ uri: { fsPath: "/r" } }],
      registerTextDocumentContentProvider: disposable,
      onDidSaveTextDocument: disposable,
      onDidCloseTextDocument: (fn: (doc: unknown) => void) => h.closed.push(fn),
      openTextDocument: async () => h.doc,
      applyEdit: h.applyEdit,
    },
  };
});
vi.mock("../backend", () => ({ isBackendUp: async () => true }));
vi.mock("../project", () => ({ currentProjectId: () => "proj", withProject: h.withProject }));

const TEXT = "def a():\n    x = 1\n";
const DIFF = "--- a\n+++ b\n@@ -2 +2 @@\n-    x = 1\n+    x = 2\n";
const patch = (over: Partial<Patch> = {}): Patch => ({ patch_id: "p1", pattern: "weak_hash", line: 2, verified: true, diff: DIFF, description: null, source: "template", ...over });

const uri = { scheme: "file", toString: () => "file:///r/a.py", with: () => ({ toString: () => "axiom-patch:/r/a.py" }) };
let text = TEXT;
const doc = { uri, fileName: "/r/a.py", languageId: "python", isDirty: false, getText: () => text, positionAt: (n: number) => n };
const generate = vi.fn<AxiomClient["generatePatches"]>();
const setStatus = vi.fn<AxiomClient["setPatchStatus"]>(async () => undefined);
const fn = { id: "f", label: "a", risk_score: 0.9, language: "python", file_path: "a.py", start_line: 1, end_line: 2 };
let risky = true;
let provider: PatchFixes;

const actions = (triggerKind: number) =>
  provider.provideCodeActions(doc as unknown as vscode.TextDocument, { start: { line: 0 } } as vscode.Range, { triggerKind } as vscode.CodeActionContext);
const run = (id: string, ...args: unknown[]) => h.commands.get(id)!(...args);

beforeEach(() => {
  vi.clearAllMocks();
  h.commands.clear();
  h.closed.length = 0;
  h.doc = doc;
  text = TEXT;
  risky = true;
  generate.mockResolvedValue([patch()]);
  const context = { subscriptions: [] } as unknown as vscode.ExtensionContext;
  const client = { generatePatches: generate, setPatchStatus: setStatus } as unknown as AxiomClient;
  provider = new PatchFixes(context, client, () => fn, () => risky);
  provider.register();
});

describe("on-demand generation", () => {
  it("does not call the backend on cursor moves, only offers to", async () => {
    expect((await actions(2)).map((a) => a.title)).toEqual(["AXIOM: Find fixes for this line"]);
    risky = false;
    expect(await actions(2)).toEqual([]);
    expect(await actions(1)).toEqual([]);
    expect(generate).not.toHaveBeenCalled();
  });
  it("generates when the light bulb is opened explicitly, then reuses the result", async () => {
    expect((await actions(1)).map((a) => a.title)).toEqual(["AXIOM: Apply fix, checks passed, not proof (weak_hash)"]);
    await actions(2);
    expect(generate).toHaveBeenCalledTimes(1);
  });
});

describe("apply safety", () => {
  const preview = () => run("axiom.previewFix", uri, "proj", "p1");

  it("applies a confirmed verified patch and marks it accepted", async () => {
    await actions(1);
    await preview();
    expect(h.applyEdit).toHaveBeenCalledTimes(1);
    expect(setStatus).toHaveBeenCalledWith("proj", "p1", "accept");
  });
  it("never applies an unverified patch", async () => {
    generate.mockResolvedValue([patch({ verified: false })]);
    await actions(1);
    await preview();
    expect(h.executeCommand).toHaveBeenCalledWith("vscode.diff", expect.anything(), expect.anything(), expect.stringContaining("unverified"));
    expect(h.info).not.toHaveBeenCalled();
    expect(h.applyEdit).not.toHaveBeenCalled();
  });
  it("re-checks staleness after the confirm", async () => {
    await actions(1);
    h.info.mockImplementationOnce(async () => ((text = "edited\n"), "Apply"));
    await preview();
    expect(h.applyEdit).not.toHaveBeenCalled();
    expect(h.warn).toHaveBeenCalledWith(expect.stringContaining("changed"));
  });
  it("refuses a diff that does not match the file", async () => {
    generate.mockResolvedValue([patch({ diff: DIFF.replace("x = 1", "y = 1") })]);
    await actions(1);
    await preview();
    expect(h.applyEdit).not.toHaveBeenCalled();
    expect(h.error).toHaveBeenCalledWith(expect.stringContaining("does not match"));
  });
  it("ignores forged command arguments", async () => {
    await run("axiom.previewFix", uri, { text: TEXT, projectId: "proj", patches: [] }, patch());
    await run("axiom.previewFix", uri, "proj", "forged");
    expect(h.executeCommand).not.toHaveBeenCalled();
    expect(h.applyEdit).not.toHaveBeenCalled();
    generate.mockResolvedValue([patch({ verified: false })]);
    await actions(1);
    await run("axiom.previewFix", uri, "proj", "p1", { verified: true, diff: DIFF });
    expect(h.applyEdit).not.toHaveBeenCalled();
  });
});

describe("findFix guard", () => {
  it("fetches only for saved-workspace files", async () => {
    await run("axiom.findFix", uri, 1);
    expect(generate).toHaveBeenCalledTimes(1);
    for (const other of [{ ...doc, fileName: "/elsewhere/a.py" }, { ...doc, uri: { ...uri, scheme: "untitled" } }]) {
      h.doc = other;
      await run("axiom.findFix", other.uri, 1);
    }
    expect(generate).toHaveBeenCalledTimes(1);
    expect(h.withProject).toHaveBeenCalledTimes(1);
  });
});

describe("cache", () => {
  it("drops a failed fetch so the next request retries", async () => {
    generate.mockRejectedValueOnce(new Error("boom"));
    expect(await actions(1)).toEqual([]);
    expect(await actions(1)).toHaveLength(1);
    expect(generate).toHaveBeenCalledTimes(2);
  });
  it("drops the entry when the document closes", async () => {
    await actions(1);
    h.closed.forEach((close) => close(doc));
    await actions(1);
    expect(generate).toHaveBeenCalledTimes(2);
  });
});
