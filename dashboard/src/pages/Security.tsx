// Security.tsx — per-file security findings: scan a file for AST-verified patches, see what each fixes and its diff.
import { useCallback, useEffect, useMemo, useState } from "react";
import { ShieldCheckIcon } from "@phosphor-icons/react";
import AddProject from "../components/AddProject";
import { api, describeError, isNoGraph, type GraphResponse, type PatchOut } from "../api";
import PatchCard from "../components/PatchCard";
import { Card, EmptyState, ErrorState, Explainer, PageHeader, RiskBadge, Skeleton } from "../components/ui";
import { useApp } from "../context";

type FileRow = { path: string; risk: number; fns: number; signals: string[]; top?: { name: string; risk: number; signals: string[] } };
type FileState = { busy?: boolean; error?: string; patches?: PatchOut[] };
const SCAN_TOP = 5;

export default function Security() {
  const { projectId, socket } = useApp();
  const [graph, setGraph] = useState<GraphResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [state, setState] = useState<Record<string, FileState>>({});

  const load = useCallback(async () => {
    if (!projectId) return;
    setError(null);
    try {
      setGraph(await api.graph(projectId));
    } catch (e) {
      if (isNoGraph(e)) setGraph({ nodes: [], edges: [], total_nodes: 0, page: 1 });
      else setError(describeError(e));
    }
  }, [projectId]);
  useEffect(() => {
    void load();
  }, [load, socket.version]);

  const files = useMemo(() => {
    const m = new Map<string, FileRow>();
    for (const n of graph?.nodes ?? []) {
      const f = m.get(n.file_path) ?? { path: n.file_path, risk: 0, fns: 0, signals: [] };
      const sigs = n.signals ?? n.features?.signals ?? [];
      const top = n.risk_score > f.risk || !f.top ? { name: n.label, risk: n.risk_score, signals: sigs } : f.top;
      m.set(n.file_path, { path: f.path, risk: Math.max(f.risk, n.risk_score), fns: f.fns + 1, signals: [...new Set([...f.signals, ...sigs])], top });
    }
    return [...m.values()].sort((a, b) => b.risk - a.risk);
  }, [graph]);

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
    for (const f of files.slice(0, SCAN_TOP)) await scan(f.path);
  };

  const anyBusy = Object.values(state).some((s) => s.busy);

  return (
    <>
      <PageHeader
        title="Security"
        description="Dangerous patterns found per file, each with a verified fix you can review."
        actions={
          files.length > 0 && (
            <button type="button" disabled={anyBusy} onClick={() => void scanTop()} className="rounded-md bg-accent px-3 py-2 text-sm font-medium text-accent-fg disabled:opacity-60">
              {anyBusy ? "Scanning..." : `Scan ${Math.min(SCAN_TOP, files.length)} riskiest files`}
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
        {error && <ErrorState message={error} onRetry={() => void load()} />}
        {!projectId ? (
          <EmptyState
            icon={<ShieldCheckIcon size={40} weight="thin" />}
            title="Add your first project"
            hint="Give AXIOM a folder on the machine running the server. Files with risky code are listed here. Or use VS Code: AXIOM: Scan workspace."
            action={<AddProject />}
          />
        ) : !graph && !error ? (
          <Skeleton className="h-40" />
        ) : graph && files.length === 0 ? (
          <EmptyState icon={<ShieldCheckIcon size={40} weight="thin" />} title="Nothing analyzed yet" hint="Scan the project from VS Code (AXIOM: Scan workspace), then scan files for fixes here." />
        ) : (
          <ul className="space-y-6">
            {files.map((f) => {
              const st = state[f.path] ?? {};
              return (
                <li key={f.path}>
                  <Card
                    title={f.path}
                    subtitle={`${f.fns} ${f.fns === 1 ? "function" : "functions"}. Risk shown is the riskiest one.`}
                    testId="security-file"
                    actions={
                      <span className="flex shrink-0 items-center gap-3">
                        <RiskBadge score={f.risk} />
                        <button type="button" disabled={st.busy} onClick={() => void scan(f.path)} className="rounded-md border border-line px-3 py-1.5 text-xs text-slate-100 transition-colors hover:border-slate-400 disabled:opacity-60">
                          {st.busy ? "Scanning..." : st.patches ? "Scan again" : "Scan for fixes"}
                        </button>
                      </span>
                    }
                  >
                    <p data-testid="file-findings" className="mb-3 text-sm text-slate-300">
                      {f.signals.length > 0 ? (
                        <>
                          Detected: <span className="font-mono text-risk-med">{f.signals.join(", ")}</span>
                          {f.top && f.top.signals.length > 0 && <> (top finding: <span className="font-mono">{f.top.name}</span>, risk {f.top.risk.toFixed(2)})</>}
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
        )}
      </div>
    </>
  );
}
