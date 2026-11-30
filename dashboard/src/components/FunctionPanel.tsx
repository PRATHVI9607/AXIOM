// FunctionPanel.tsx — side panel for a selected function: location, callers/callees, signals, blast radius, patches.
import { useState } from "react";
import { SealCheckIcon, WarningDiamondIcon } from "@phosphor-icons/react";
import { api, describeError, type FnRef, type FunctionAnalysis, type FunctionDetail, type PatchOut } from "../api";
import DiffView from "./DiffView";
import { ErrorState, RiskBadge } from "./ui";

interface Props {
  projectId: string;
  detail: FunctionDetail | null;
  analysis: FunctionAnalysis | null;
  error: string | null;
  onSelect: (id: string) => void;
}

function RefList({ title, items, onSelect }: { title: string; items: FnRef[]; onSelect: (id: string) => void }) {
  return (
    <div>
      <h3 className="mb-1 text-xs text-slate-500">
        {title} ({items.length})
      </h3>
      {items.length === 0 ? (
        <div className="text-xs text-slate-600">none</div>
      ) : (
        <ul className="flex flex-wrap gap-1">
          {items.slice(0, 30).map((r) => (
            <li key={r.id}>
              <button
                type="button"
                onClick={() => onSelect(r.id)}
                className="rounded-md border border-line bg-ink-850 px-1.5 py-0.5 font-mono text-[11px] text-slate-300 hover:border-accent"
              >
                {r.label}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function FunctionPanel({ projectId, detail, analysis, error, onSelect }: Props) {
  const [patches, setPatches] = useState<PatchOut[] | null>(null);
  const [patchError, setPatchError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function generate() {
    if (!detail) return;
    setBusy(true);
    setPatchError(null);
    try {
      setPatches(await api.generatePatches(projectId, detail.file_path));
    } catch (e) {
      setPatchError(describeError(e));
    } finally {
      setBusy(false);
    }
  }

  const name = detail?.label ?? analysis?.function_name ?? "";
  const risk = detail?.risk_score ?? analysis?.risk_score ?? 0;
  const metrics = Object.entries(detail?.metrics ?? {});

  return (
    <div className="space-y-4" data-testid="function-panel">
      {error && <ErrorState message={error} />}
      <div className="flex items-center justify-between gap-2">
        <h2 className="truncate font-mono text-sm text-slate-100">{name}</h2>
        <RiskBadge score={risk} />
      </div>
      {detail && (
        <div className="break-all font-mono text-[11px] text-slate-500">
          {detail.file_path}:{detail.start_line}
          {detail.end_line > detail.start_line ? `-${detail.end_line}` : ""}
        </div>
      )}

      {detail && (
        <>
          <RefList title="Callers" items={detail.callers} onSelect={onSelect} />
          <RefList title="Callees" items={detail.callees} onSelect={onSelect} />
          {detail.signals.length > 0 && (
            <ul aria-label="Risk signals" className="flex flex-wrap gap-1">
              {detail.signals.map((sig) => (
                <li key={sig} className="rounded-md border border-risk-med/40 bg-ink-850 px-1.5 py-0.5 font-mono text-[11px] text-risk-med">
                  {sig}
                </li>
              ))}
            </ul>
          )}
          {metrics.length > 0 && (
            <dl aria-label="Metrics" className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
              {metrics.map(([k, v]) => (
                <div key={k} className="flex gap-1.5">
                  <dt className="text-slate-500">{k}</dt>
                  <dd className="font-mono text-slate-300">{Number.isInteger(v) ? v : v.toFixed(2)}</dd>
                </div>
              ))}
            </dl>
          )}
        </>
      )}

      <section aria-label="Blast radius">
        <h3 className="mb-1.5 text-xs text-slate-500">
          Blast radius ({analysis?.blast_radius.length ?? 0}){analysis ? ` · ${analysis.analysis_time_ms} ms` : ""}
        </h3>
        <ul className="space-y-2">
          {analysis?.blast_radius.map((b) => (
            <li key={b.function_id} className="rounded-md border border-line bg-ink-850 p-2" data-testid="blast-entry">
              <div className="flex items-center justify-between gap-2">
                <button type="button" onClick={() => onSelect(b.function_id)} className="truncate font-mono text-xs text-slate-200 hover:text-accent">
                  {b.function_name}
                </button>
                <RiskBadge score={b.risk_score} />
              </div>
              <div className="mt-1 text-[11px] text-slate-500">{b.failure_reason}</div>
              {b.failure_path.length > 1 && (
                <div className="mt-1 break-words font-mono text-[11px] text-slate-600">{b.failure_path.join(" › ")}</div>
              )}
            </li>
          ))}
          {analysis && analysis.blast_radius.length === 0 && <li className="text-xs text-slate-500">No downstream functions affected.</li>}
        </ul>
      </section>

      {detail && (
        <section aria-label="Patches" className="space-y-2">
          <button
            type="button"
            onClick={() => void generate()}
            disabled={busy}
            className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-fg disabled:opacity-60"
          >
            {busy ? "Generating..." : "Generate patches"}
          </button>
          {patchError && <ErrorState message={patchError} />}
          {patches && patches.length === 0 && <div className="text-xs text-slate-500">No patchable risk patterns found in this file.</div>}
          {patches?.map((p) => (
            <article key={p.patch_id} className="space-y-1.5 rounded-md border border-line bg-ink-850 p-2" data-testid="patch">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="font-mono text-slate-200">
                  {p.pattern}
                  {p.line ? `:${p.line}` : ""}
                </span>
                {p.verified ? (
                  <span className="inline-flex items-center gap-1 text-risk-low">
                    <SealCheckIcon size={14} weight="bold" aria-hidden /> verified
                  </span>
                ) : (
                  <span className="inline-flex items-center gap-1 text-risk-med">
                    <WarningDiamondIcon size={14} weight="bold" aria-hidden /> unverified
                  </span>
                )}
              </div>
              {p.description && <div className="text-[11px] text-slate-500">{p.description}</div>}
              <DiffView diff={p.diff ?? `- ${p.original}\n+ ${p.patched}`} />
            </article>
          ))}
        </section>
      )}
    </div>
  );
}
