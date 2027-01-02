// FunctionPanel.tsx — side panel for a selected function: location, callers/callees, signals, blast radius, test impact, patches.
import { useEffect, useState } from "react";
import { api, describeError, type FnRef, type FunctionAnalysis, type FunctionDetail, type PatchOut, type SimilarResult, ApiError } from "../api";
import BreakIt from "./BreakIt";
import PatchCard from "./PatchCard";
import TestImpact from "./TestImpact";
import { RuntimeSection } from "./Runtime";
import { breakdownRows, functionReason } from "../lib/explain";
import { signalTitle, TAINT_TEXT, TIP } from "../lib/glossary";
import { RISK_LABEL, RISK_NOTE, RISK_RANGE, riskBand } from "../lib/risk";
import { BAND_BG, BAND_TEXT, BTN, ErrorState, PanelSection, RiskBadge } from "./ui";

interface Props {
  projectId: string;
  detail: FunctionDetail | null;
  analysis: FunctionAnalysis | null;
  error: string | null;
  onSelect: (id: string) => void;
}

const STEP = 30;

export function MoreButton({ shown, total, onMore }: { shown: number; total: number; onMore: () => void }) {
  if (shown >= total) return null;
  return (
    <button type="button" onClick={onMore} className="mt-2 text-xs text-accent hover:underline">
      Show more ({shown} of {total})
    </button>
  );
}

function RefList({ title, items, total, onSelect }: { title: string; items: FnRef[]; total: number; onSelect: (id: string) => void }) {
  const [limit, setLimit] = useState(STEP);
  return (
    <div>
      <h4 className="mb-2 text-xs text-muted">
        {title} ({total})
      </h4>
      {items.length === 0 ? (
        <div className="text-xs text-muted">None found</div>
      ) : (
        <ul className="flex flex-wrap gap-1.5">
          {items.slice(0, limit).map((r) => (
            <li key={r.id}>
              <button type="button" onClick={() => onSelect(r.id)} className="break-all rounded-md border border-line px-2 py-1 text-left font-mono text-xs text-fg transition-colors hover:border-muted hover:bg-ink-850">
                {r.label}
              </button>
            </li>
          ))}
        </ul>
      )}
      <MoreButton shown={Math.min(limit, items.length)} total={items.length} onMore={() => setLimit((n) => n + STEP)} />
      {total > items.length && limit >= items.length && <p className="mt-1 text-xs text-muted">Only the first {items.length} are listed</p>}
    </div>
  );
}

function WhyScore({ detail }: { detail: FunctionDetail }) {
  const band = riskBand(detail.risk_score);
  const lines = detail.metrics.loc ?? Math.max(1, detail.end_line - detail.start_line + 1);
  const rows = breakdownRows(detail.risk_breakdown, lines, detail.metrics.branches);
  const taint = Object.entries(detail.taint);
  return (
    <PanelSection label="Why this score" info={TIP.risk}>
      <p className="text-sm text-fg-2">
        <span className={`font-medium ${BAND_TEXT[band]}`}>
          {detail.risk_score.toFixed(2)} {RISK_LABEL[band]}
        </span>{" "}
        ({RISK_RANGE[band]}). {RISK_NOTE[band]}
      </p>
      {rows.length === 0 && <p className="text-xs text-muted">This function has no score details.</p>}
      <ul className="space-y-4">
        {rows.map((r) => (
          <li key={r.key} data-testid="breakdown-row">
            <div className="flex items-baseline justify-between gap-2 text-sm">
              <span className="text-fg">{r.title}</span>
              <span className="tabular-nums text-fg-2">+{r.value.toFixed(2)}</span>
            </div>
            <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-ink-800" aria-hidden>
              {/* width is runtime data */}
              <div className={`h-full ${BAND_BG[band]}`} style={{ width: `${Math.round(r.share * 100)}%` }} />
            </div>
            <p className="mt-2 text-xs text-fg-2">{r.why}</p>
            <p className="mt-0.5 text-xs text-fg-2">
              <span className="font-medium text-fg">Fix:</span> {r.fix}
            </p>
          </li>
        ))}
      </ul>
      {taint.length > 0 && (
        <ul aria-label="Taint" className="space-y-1 text-xs text-fg-2">
          {taint.map(([sink, v]) => (
            <li key={sink}>
              <span className="font-mono text-fg">{sink}</span>: {v === "tainted" ? TAINT_TEXT.tainted : v === "constant" ? TAINT_TEXT.constant : v}
            </li>
          ))}
        </ul>
      )}
    </PanelSection>
  );
}

function RelatedFunctions({ projectId, fid, onSelect }: { projectId: string; fid: string; onSelect: (id: string) => void }) {
  const [related, setRelated] = useState<SimilarResult | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let stale = false; // ignore late responses for a previous function
    setRelated(null);
    setErr(null);
    api
      .similarFunctions(projectId, fid)
      .then((r) => !stale && setRelated(r))
      .catch((e: unknown) => {
        if (stale || (e instanceof ApiError && (e.status === 404 || e.status === 409))) return;
        setErr(describeError(e));
      });
    return () => {
      stale = true;
    };
  }, [projectId, fid]);

  const items = related?.results ?? [];
  if (items.length === 0 && !err) return null;
  return (
    <PanelSection label="Related functions" title="Similar code">
      {related && !related.semantic && <p className="text-xs text-muted">Found by matching words only</p>}
      {err && <ErrorState message={err} />}
      <ol className="space-y-2">
        {items.map((s) => (
          <li key={s.function_id} data-testid="similar-entry">
            <button
              type="button"
              onClick={() => onSelect(s.function_id)}
              className="flex w-full items-center justify-between gap-2 rounded-md border border-line px-3 py-2 text-left transition-colors hover:border-muted hover:bg-ink-850"
            >
              <span className="min-w-0 flex-1">
                <span className="block truncate font-mono text-xs text-fg">{s.label}</span>
                <span className="block break-all font-mono text-[12px] text-muted">
                  {s.file_path}:{s.start_line}
                </span>
              </span>
              <span className="flex shrink-0 items-center gap-2">
                <RiskBadge score={s.risk_score} />
              </span>
            </button>
          </li>
        ))}
      </ol>
    </PanelSection>
  );
}

export default function FunctionPanel({ projectId, detail, analysis, error, onSelect }: Props) {
  const [patches, setPatches] = useState<PatchOut[] | null>(null);
  const [patchError, setPatchError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [blastShown, setBlastShown] = useState(25);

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
  const lines = detail ? (detail.metrics.loc ?? Math.max(1, detail.end_line - detail.start_line + 1)) : 0;
  const branches = detail?.metrics.branches;
  const blast = analysis?.blast_radius ?? [];

  return (
    <div className="space-y-5 pb-8" data-testid="function-panel">
      {error && <ErrorState message={error} />}
      <div className="space-y-2">
        <div className="flex items-start justify-between gap-3">
          <h2 className="min-w-0 break-all font-mono text-base font-medium text-fg">{name}</h2>
          <RiskBadge score={risk} />
        </div>
        {detail && (
          <>
            <p className="break-all font-mono text-[12px] text-muted">
              {detail.file_path}:{detail.start_line}
              {detail.end_line > detail.start_line ? `-${detail.end_line}` : ""}
            </p>
            <p aria-label="Metrics" className="text-xs text-fg-2">
              {functionReason([], lines, branches)}
            </p>
            {detail.signals.length > 0 && (
              <ul aria-label="Risk signals" className="flex flex-wrap gap-1.5">
                {detail.signals.map((sig) => (
                  <li key={sig} className="rounded-md bg-risk-crit/10 px-2 py-0.5 text-xs text-risk-crit">
                    {signalTitle(sig)}
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </div>

      {detail && <WhyScore detail={detail} />}

      <PanelSection label="Blast radius" title={`If it fails, ${analysis ? blast.length : "…"} ${blast.length === 1 ? "caller is" : "callers are"} likely to break`} info={TIP.blast}>
        <ul className="space-y-2">
          {blast.slice(0, blastShown).map((b) => (
            <li key={b.function_id} data-testid="blast-entry">
              <button type="button" onClick={() => onSelect(b.function_id)} className="flex w-full items-start justify-between gap-3 rounded-md border border-line px-3 py-2 text-left transition-colors hover:border-muted hover:bg-ink-850">
                <span className="min-w-0">
                  <span className="block truncate font-mono text-xs text-fg">{b.function_name}</span>
                  <span className="mt-0.5 block text-xs text-muted">{b.failure_reason}</span>
                  {b.failure_path.length > 2 && <span className="mt-0.5 block break-words font-mono text-[12px] text-muted">{b.failure_path.join(" › ")}</span>}
                </span>
                <RiskBadge score={b.risk_score} />
              </button>
            </li>
          ))}
          {analysis && blast.length === 0 && <li className="text-xs text-muted">Nothing calls it, so nothing else breaks</li>}
        </ul>
        {analysis && <MoreButton shown={Math.min(blastShown, blast.length)} total={blast.length} onMore={() => setBlastShown((n) => n + 50)} />}
      </PanelSection>

      {detail?.file_path.endsWith(".py") && <BreakIt fid={detail.id} />}

      {detail && (
        <PanelSection label="Connections">
          <RefList title="Callers" items={detail.callers} total={detail.caller_total} onSelect={onSelect} />
          <RefList title="Calls" items={detail.callees} total={detail.callee_total} onSelect={onSelect} />
        </PanelSection>
      )}

      {detail && (
        <PanelSection label="Patches" title="Fixes for this file">
          <button type="button" onClick={() => void generate()} disabled={busy} className={BTN}>
            {busy ? "Looking for fixes..." : "Generate patches"}
          </button>
          {patchError && <ErrorState message={patchError} />}
          {patches && patches.length === 0 && <p className="text-xs text-muted">No pattern here that AXIOM can fix</p>}
          {patches?.map((p) => (
            <PatchCard key={p.patch_id} patch={p} />
          ))}
        </PanelSection>
      )}

      {detail && <TestImpact projectId={projectId} fid={detail.id} />}
      {detail && <RelatedFunctions projectId={projectId} fid={detail.id} onSelect={onSelect} />}
      {detail && <RuntimeSection projectId={projectId} fid={detail.id} />}
    </div>
  );
}
