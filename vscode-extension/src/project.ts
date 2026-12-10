// project.ts — resolve / create the AXIOM project that backs the open workspace folder.
import * as vscode from "vscode";
import type { AxiomClient } from "./axiomClient";
import { AxiomError } from "./util";

const key = (folder: vscode.WorkspaceFolder) => `axiom.project.${folder.uri.fsPath}`;

/** Project id for this workspace: the one created by the extension, else the `axiom.projectId` setting. */
export function currentProjectId(context: vscode.ExtensionContext): string {
  const folder = vscode.workspace.workspaceFolders?.[0];
  return (folder && context.workspaceState.get<string>(key(folder))) || vscode.workspace.getConfiguration("axiom").get<string>("projectId", "default");
}

/** Pin the project id for this workspace (wins over the `axiom.projectId` setting). */
export async function setProjectId(context: vscode.ExtensionContext, id: string): Promise<void> {
  const folder = vscode.workspace.workspaceFolders?.[0];
  if (folder) await context.workspaceState.update(key(folder), id);
  else await vscode.workspace.getConfiguration("axiom").update("projectId", id, vscode.ConfigurationTarget.Workspace);
}

/** Create the project if none is stored; `recreate` forces a fresh one (stale id after a DB reset). */
export async function ensureProject(context: vscode.ExtensionContext, client: AxiomClient, recreate = false): Promise<string> {
  const folder = vscode.workspace.workspaceFolders?.[0];
  if (!folder) throw new AxiomError("Open a folder first.", 0);
  const stored = context.workspaceState.get<string>(key(folder));
  if (stored && !recreate) return stored;
  const id = await client.createProject(folder.name, folder.uri.fsPath);
  await context.workspaceState.update(key(folder), id);
  return id;
}

/** Run an operation on the workspace project, recreating the project once if the backend says 404. */
export async function withProject<T>(context: vscode.ExtensionContext, client: AxiomClient, op: (projectId: string) => Promise<T>): Promise<{ result: T; projectId: string }> {
  let projectId = await ensureProject(context, client);
  try {
    return { result: await op(projectId), projectId };
  } catch (e) {
    if (!(e instanceof AxiomError && e.status === 404)) throw e;
    projectId = await ensureProject(context, client, true);
    return { result: await op(projectId), projectId };
  }
}
