// Security.tsx — per-file security findings, server-paged: scan a file for AST-verified patches, see what each fixes and its diff.
import { useCallback, useState } from "react";
import { ShieldCheckIcon } from "@phosphor-icons/react";
import AddProject from "../components/AddProject";
import { api, describeError, type FileFinding, type Page, type PatchOut } from "../api";
import PatchCard from "../components/PatchCard";
import Pager, { PAGE_SIZES } from "../components/Pager";
import QueryView from "../components/QueryView";
import { BTN, BTN_PRIMARY, Card, EmptyState, ErrorState, Explainer, PageHeader, RiskBadge } from "../components/ui";
import { signalTitle } from "../lib/glossary";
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
        description="Dangerous code in each file, riskiest first"
        actions={
          items.length > 0 && (
            <button type="button" disabled={anyBusy} onClick={() => void scanTop()} className={BTN_PRIMARY}>
              {anyBusy ? "Scanning..." : `Scan ${Math.min(SCAN_TOP, items.length)} riskiest files`}
            </button>
          )
        }
      />
      <div className="space-y-6">
        <Explainer
          finds="AXIOM looks for code where outside input can run commands, change a query or open files."
          matters=""
          todo="press Scan for fixes on a file, read the suggested change, then apply it to your code."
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
              <input type="search" aria-label="Filter files" placeholder="Filter by path" value={text} onChange={(e) => setText(e.target.value)} className="h-9 w-64 rounded-md border border-line bg-ink-850 px-3 text-sm text-fg placeholder:text-muted" />
              <label className="flex items-center gap-2 text-sm text-fg-2">
                <input type="checkbox" checked={flagged} onChange={(e) => patch({ flagged: e.target.checked ? "1" : null, page: null })} className="h-4 w-4 accent-accent" />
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
                  <ul className="space-y-3">
                    {d.items.map((f) => {
                      const st = state[f.file_path] ?? {};
                      return (
                        <li key={f.file_path}>
                          <Card
                            title={f.file_path}
                            subtitle={`${f.functions} ${f.functions === 1 ? "function" : "functions"}${f.signals.length > 0 ? "" : ", no risky patterns"}`}
                            testId="security-file"
                            actions={
                              <span className="flex shrink-0 items-center gap-3">
                                <RiskBadge score={f.risk_score} />
                                <button type="button" disabled={st.busy} onClick={() => void scan(f.file_path)} className={BTN}>
                                  {st.busy ? "Scanning..." : st.patches ? "Scan again" : "Scan for fixes"}
                                </button>
                              </span>
                            }
                          >
                            {f.signals.length > 0 && (
                              <p data-testid="file-findings" className="text-sm text-fg-2">
                                <span className="font-medium text-risk-crit">{f.signals.map(signalTitle).join(", ")}</span>
                                {f.top_signals.length > 0 && (
                                  <>
                                    {". Worst in "}
                                    <button type="button" onClick={() => openFunction(f.top_id)} className="font-mono text-accent hover:underline">
                                      {f.top_name}
                                    </button>
                                  </>
                                )}
                              </p>
                            )}
                            {st.error && <ErrorState message={st.error} />}
                            {st.patches && st.patches.length === 0 && <p className="mt-3 text-sm text-muted">No pattern here that AXIOM can fix</p>}
                            {st.patches && st.patches.length > 0 && (
                              <div className="mt-4 space-y-3">
                                {st.patches.map((p) => (
                                  <PatchCard key={p.patch_id} patch={p} />
                                ))}
                              </div>
                            )}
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
