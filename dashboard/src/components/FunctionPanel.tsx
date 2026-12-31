// FunctionPanel.tsx — side panel for a selected function: location, callers/callees, signals, blast radius, patches.
import { useEffect, useState } from "react";
import { api, describeError, type FnRef, type FunctionAnalysis, type FunctionDetail, type PatchOut, type SimilarFn, ApiError } from "../api";
import PatchCard from "./PatchCard";
import { RuntimeSection } from "./Runtime";
import { breakdownRows } from "../lib/explain";
import { TAINT_TEXT, TIP } from "../lib/glossary";
import { RISK_LABEL, RISK_NOTE, RISK_RANGE, riskBand } from "../lib/risk";
import { BAND_BG, BAND_TEXT, ErrorState, InfoTip, RiskBadge } from "./ui";

interface Props {
  projectId: string;
  detail: FunctionDetail | null;
  analysis: FunctionAnalysis | null;
  error: string | null;
  onSelect: (id: string) => void;
}

const STEP = 30;

function MoreButton({ shown, total, onMore }: { shown: number; total: number; onMore: () => void }) {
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
      <h3 className="mb-1 text-xs text-slate-400">
        {title} ({total})
      </h3>
      {items.length === 0 ? (
        <div className="text-xs text-slate-400">none</div>
      ) : (
        <ul className="flex flex-wrap gap-1">
          {items.slice(0, limit).map((r) => (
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
      <MoreButton shown={Math.min(limit, items.length)} total={items.length} onMore={() => setLimit((n) => n + STEP)} />
      {total > items.length && limit >= items.length && <p className="mt-1 text-xs text-slate-400">Only the first {items.length} are listed.</p>}
    </div>
  );
}

function WhyScore({ detail }: { detail: FunctionDetail }) {
  const band = riskBand(detail.risk_score);
  const lines = detail.metrics.loc ?? Math.max(1, detail.end_line - detail.start_line + 1);
  const rows = breakdownRows(detail.risk_breakdown, lines, detail.metrics.branches);
  const taint = Object.entries(detail.taint);
  return (
    <section aria-label="Why this score" className="space-y-3">
      <h3 className="flex items-center gap-2 text-xs text-slate-300">
        Why this score
        <InfoTip label="Why this score">{TIP.risk}</InfoTip>
      </h3>
      <p className="text-xs text-slate-300">
        <span className={`font-medium ${BAND_TEXT[band]}`}>
          {detail.risk_score.toFixed(2)} {RISK_LABEL[band]}
        </span>{" "}
        ({RISK_RANGE[band]}). {RISK_NOTE[band]}
      </p>
      {rows.length === 0 && <p className="text-xs text-slate-400">No score breakdown available for this function.</p>}
      <ul className="space-y-2">
        {rows.map((r) => (
          <li key={r.key} data-testid="breakdown-row">
            <div className="flex items-center justify-between gap-2 text-xs">
              <span className="text-slate-100">{r.title}</span>
              <span className="font-mono tabular-nums text-slate-300">+{r.value.toFixed(2)}</span>
            </div>
            <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-ink-800" aria-hidden>
              {/* width is runtime data */}
              <div className={`h-full ${BAND_BG[band]}`} style={{ width: `${Math.round(r.share * 100)}%` }} />
            </div>
            <p className="mt-1 text-[11px] text-slate-400">{r.why}</p>
            <p className="text-[11px] text-slate-300">Fix: {r.fix}</p>
          </li>
        ))}
      </ul>
      {typeof detail.gnn_risk === "number" && (
        <div className="flex items-center justify-between gap-2 text-xs" data-testid="gnn-risk">
          <span className="text-slate-100">Graph model score</span>
          <span className={`font-mono tabular-nums ${BAND_TEXT[riskBand(detail.gnn_risk)]}`}>
            {detail.gnn_risk.toFixed(2)} {RISK_LABEL[riskBand(detail.gnn_risk)]}
          </span>
        </div>
      )}
      {taint.length > 0 && (
        <ul aria-label="Taint" className="space-y-1 text-[11px] text-slate-300">
          {taint.map(([sink, v]) => (
            <li key={sink}>
              <span className="font-mono text-slate-200">{sink}</span>: {v === "tainted" ? TAINT_TEXT.tainted : v === "constant" ? TAINT_TEXT.constant : v}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function SimilarFunctions({ projectId, fid, onSelect }: { projectId: string; fid: string; onSelect: (id: string) => void }) {
  const [items, setItems] = useState<SimilarFn[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let stale = false; // ignore late responses for a previous function
    setItems([]);
    setErr(null);
    api
      .similarFunctions(projectId, fid)
      .then((r) => !stale && setItems(r))
      .catch((e: unknown) => {
        if (stale || (e instanceof ApiError && (e.status === 404 || e.status === 409))) return;
        setErr(describeError(e));
      });
    return () => {
      stale = true;
    };
  }, [projectId, fid]);

  if (items.length === 0 && !err) return null;
  return (
    <section aria-label="Similar functions" className="space-y-2">
      <h3 className="text-xs text-slate-300">Similar functions</h3>
      {err && <ErrorState message={err} />}
      <ul className="space-y-1">
        {items.map((s) => (
          <li key={s.function_id} data-testid="similar-entry">
            <button
              type="button"
              onClick={() => onSelect(s.function_id)}
              className="flex w-full items-center justify-between gap-2 rounded-md border border-line bg-ink-850 p-2 text-left hover:border-accent"
            >
              <span className="min-w-0">
                <span className="block truncate font-mono text-xs text-slate-200">{s.label}</span>
                <span className="block break-all font-mono text-[11px] text-slate-400">
                  {s.file_path}:{s.start_line}
                </span>
              </span>
              <span className="flex shrink-0 items-center gap-2">
                <span className="font-mono text-xs tabular-nums text-slate-300">{Math.round(s.similarity * 100)}%</span>
                <RiskBadge score={s.risk_score} />
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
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
  const metrics = Object.entries(detail?.metrics ?? {});

  return (
    <div className="space-y-4" data-testid="function-panel">
      {error && <ErrorState message={error} />}
      <div className="flex items-center justify-between gap-2">
        <h2 className="truncate font-mono text-sm text-slate-100">{name}</h2>
        <RiskBadge score={risk} />
      </div>
      {detail && (
        <div className="break-all font-mono text-[11px] text-slate-400">
          {detail.file_path}:{detail.start_line}
          {detail.end_line > detail.start_line ? `-${detail.end_line}` : ""}
        </div>
      )}

      {detail && (
        <>
          <RefList title="Callers" items={detail.callers} total={detail.caller_total} onSelect={onSelect} />
          <RefList title="Callees" items={detail.callees} total={detail.callee_total} onSelect={onSelect} />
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
                  <dt className="text-slate-400">{k}</dt>
                  <dd className="font-mono text-slate-300">{Number.isInteger(v) ? v : v.toFixed(2)}</dd>
                </div>
              ))}
            </dl>
          )}
        </>
      )}

      {detail && <WhyScore detail={detail} />}
      {detail && <RuntimeSection projectId={projectId} fid={detail.id} />}
      {detail && <SimilarFunctions projectId={projectId} fid={detail.id} onSelect={onSelect} />}

      <section aria-label="Blast radius">
        <h3 className="mb-2 flex items-center gap-2 text-xs text-slate-300">
          Blast radius ({analysis?.blast_radius.length ?? 0}){analysis ? ` · ${analysis.analysis_time_ms} ms` : ""}
          <InfoTip label="Blast radius">{TIP.blast}</InfoTip>
        </h3>
        <ul className="space-y-2">
          {analysis?.blast_radius.slice(0, blastShown).map((b) => (
            <li key={b.function_id} className="rounded-md border border-line bg-ink-850 p-2" data-testid="blast-entry">
              <div className="flex items-center justify-between gap-2">
                <button type="button" onClick={() => onSelect(b.function_id)} className="truncate font-mono text-xs text-slate-200 hover:text-accent">
                  {b.function_name}
                </button>
                <RiskBadge score={b.risk_score} />
              </div>
              <div className="mt-1 text-[11px] text-slate-400">{b.failure_reason}</div>
              {b.failure_path.length > 1 && (
                <div className="mt-1 break-words font-mono text-[11px] text-slate-400">{b.failure_path.join(" › ")}</div>
              )}
            </li>
          ))}
          {analysis && analysis.blast_radius.length === 0 && <li className="text-xs text-slate-400">Nothing upstream breaks.</li>}
        </ul>
        {analysis && <MoreButton shown={Math.min(blastShown, analysis.blast_radius.length)} total={analysis.blast_radius.length} onMore={() => setBlastShown((n) => n + 50)} />}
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
          {patches && patches.length === 0 && <div className="text-xs text-slate-400">No patchable risk patterns found in this file.</div>}
          {patches?.map((p) => (
            <PatchCard key={p.patch_id} patch={p} />
          ))}
        </section>
      )}
    </div>
  );
}
