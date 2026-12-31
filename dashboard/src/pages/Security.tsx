// Security.tsx — per-file security findings, server-paged: scan a file for AST-verified patches, see what each fixes and its diff.
import { useCallback, useState } from "react";
import { ShieldCheckIcon } from "@phosphor-icons/react";
import AddProject from "../components/AddProject";
import { api, describeError, type FileFinding, type Page, type PatchOut } from "../api";
import PatchCard from "../components/PatchCard";
import Pager, { PAGE_SIZES } from "../components/Pager";
import QueryView from "../components/QueryView";
import { Card, EmptyState, ErrorState, Explainer, PageHeader, RiskBadge } from "../components/ui";
import { useApp } from "../context";
import { useQuery } from "../hooks/useQuery";
import { useSearchText, useUrlParams } from "../hooks/useUrlParams";
import { intParam } from "../lib/urlState";

type FileState = { busy?: boolean; error?: string; patches?: PatchOut[] };
const SCAN_TOP = 5;

export default function Security() {
  const { projectId, openFunction } = useApp();
  const [params, patch] = useUrlParams();
  const [state, setState] = useState<Record<string, FileState>>({});
  const page = intParam(params, "page", 1);
  const size = intParam(params, "size", PAGE_SIZES[0], 1, 100);
  const flagged = params.get("flagged") === "1";
  const [text, setText, urlQ] = useSearchText((q) => patch({ q, page: null }));

  const files = useQuery<Page<FileFinding>>(`files|${page}|${size}|${flagged}|${urlQ}`, (pid) =>
    api.files(pid, { limit: size, offset: (page - 1) * size, q: urlQ, flagged }),
  );
  const items = files.data?.items ?? [];

  const scan = useCallback(
    async (path: string) => {
      if (!projectId) return;
      setState((s) => ({ ...s, [path]: { busy: true } }));
      try {
        const patches = await api.generatePatches(projectId, path);
        setState((s) => ({ ...s, [path]: { patches } }));
      } catch (e) {
        setState((s) => ({ ...s, [path]: { error: describeError(e) } }));
      }
    },
    [projectId],
  );
  const scanTop = async () => {
    for (const f of items.slice(0, SCAN_TOP)) await scan(f.file_path);
  };

  const anyBusy = Object.values(state).some((s) => s.busy);

  return (
    <>
      <PageHeader
        title="Security"
        description="Dangerous patterns found per file, each with a verified fix you can review."
        actions={
          items.length > 0 && (
            <button type="button" disabled={anyBusy} onClick={() => void scanTop()} className="rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-fg disabled:opacity-60">
              {anyBusy ? "Scanning..." : `Scan ${Math.min(SCAN_TOP, items.length)} riskiest files`}
            </button>
          )
        }
      />
      <div className="space-y-6">
        <Explainer
          finds="Scans files for SQL injection, shell injection, unsafe loading and similar patterns."
          matters="Each one is a way for outside input to run code or read data."
          todo="Scan a file, read what the fix does, then apply the diff. Verified means the fix compiles and the pattern is gone."
        />
        {!projectId ? (
          <EmptyState
            icon={<ShieldCheckIcon size={40} weight="thin" />}
            title="Add your first project"
            hint="Give AXIOM a folder on the machine running the server. Files with risky code are listed here. Or use VS Code: AXIOM: Scan workspace."
            action={<AddProject />}
          />
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-4">
              <input type="search" aria-label="Filter files" placeholder="Filter by path" value={text} onChange={(e) => setText(e.target.value)} className="h-9 w-64 rounded-md border border-line bg-ink-850 px-3 text-sm text-slate-200 placeholder:text-slate-500" />
              <label className="flex items-center gap-2 text-sm text-slate-300">
                <input type="checkbox" checked={flagged} onChange={(e) => patch({ flagged: e.target.checked ? "1" : null, page: null })} className="h-4 w-4 accent-sky-400" />
                Only files with findings
              </label>
            </div>
            <QueryView
              q={files}
              icon={<ShieldCheckIcon size={40} weight="thin" />}
              notAnalyzed={{ title: "Nothing analyzed yet", hint: "Scan the project from VS Code (AXIOM: Scan workspace), then scan files for fixes here." }}
              empty={(d) => d.total === 0}
              emptyTitle={urlQ || flagged ? "No files match" : "Nothing analyzed yet"}
              emptyHint={urlQ || flagged ? "Clear the filter to see every file." : "Scan the project from VS Code (AXIOM: Scan workspace), then scan files for fixes here."}
            >
              {(d) => (
                <div className="space-y-6">
                  <ul className="space-y-4">
                    {d.items.map((f) => {
                      const st = state[f.file_path] ?? {};
                      return (
                        <li key={f.file_path}>
                          <Card
                            title={f.file_path}
                            subtitle={`${f.functions} ${f.functions === 1 ? "function" : "functions"}. Risk shown is the riskiest one.`}
                            testId="security-file"
                            actions={
                              <span className="flex shrink-0 items-center gap-3">
                                <RiskBadge score={f.risk_score} />
                                <button type="button" disabled={st.busy} onClick={() => void scan(f.file_path)} className="rounded-md border border-line px-3 py-1.5 text-xs text-slate-100 transition-colors hover:border-slate-400 disabled:opacity-60">
                                  {st.busy ? "Scanning..." : st.patches ? "Scan again" : "Scan for fixes"}
                                </button>
                              </span>
                            }
                          >
                            <p data-testid="file-findings" className="mb-3 text-sm text-slate-300">
                              {f.signals.length > 0 ? (
                                <>
                                  Detected: <span className="font-mono text-risk-med">{f.signals.join(", ")}</span>
                                  {f.top_signals.length > 0 && (
                                    <>
                                      {" "}
                                      (top finding:{" "}
                                      <button type="button" onClick={() => openFunction(f.top_id)} className="font-mono text-accent hover:underline">
                                        {f.top_name}
                                      </button>
                                      , risk {f.risk_score.toFixed(2)})
                                    </>
                                  )}
                                </>
                              ) : (
                                "No risky patterns detected."
                              )}
                            </p>
                            {st.error && <ErrorState message={st.error} />}
                            {st.patches && st.patches.length === 0 && <p className="text-sm text-slate-400">No patchable risk patterns found in this file.</p>}
                            {st.patches && st.patches.length > 0 && (
                              <div className="space-y-3">
                                {st.patches.map((p) => (
                                  <PatchCard key={p.patch_id} patch={p} />
                                ))}
                              </div>
                            )}
                            {!st.patches && !st.error && <p className="text-sm text-slate-400">Not scanned yet. Scan to look for fixable patterns.</p>}
                          </Card>
                        </li>
                      );
                    })}
                  </ul>
                  <Pager total={d.total} page={page} size={size} label="Files" onChange={patch} />
                </div>
              )}
            </QueryView>
          </>
        )}
      </div>
    </>
  );
}
