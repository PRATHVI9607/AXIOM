// ui.tsx — small dark-theme primitives shared across pages (risk badge, gauge, stat tile, states).
import type { ReactNode } from "react";
import { RISK_LABEL, riskBand, type RiskBand } from "../lib/risk";

export const BAND_TEXT: Record<RiskBand, string> = { low: "text-risk-low", med: "text-risk-med", high: "text-risk-high" };
export const BAND_BG: Record<RiskBand, string> = { low: "bg-risk-low", med: "bg-risk-med", high: "bg-risk-high" };
const BAND_STROKE: Record<RiskBand, string> = { low: "stroke-risk-low", med: "stroke-risk-med", high: "stroke-risk-high" };

/** Color plus text: the band name is always printed next to the score. */
export function RiskBadge({ score }: { score: number }) {
  const band = riskBand(score);
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-md bg-ink-800 px-2 py-0.5 font-mono text-xs font-medium ${BAND_TEXT[band]}`}
      title={`${RISK_LABEL[band]} risk`}
    >
      <span className={`h-1.5 w-1.5 rounded-full ${BAND_BG[band]}`} aria-hidden />
      <span className="sr-only">{RISK_LABEL[band]} risk </span>
      {score.toFixed(2)}
      <span aria-hidden className="text-[10px] uppercase text-slate-500">{band}</span>
    </span>
  );
}

export function Gauge({ value, label }: { value: number; label: string }) {
  const pct = Math.max(0, Math.min(1, value));
  const r = 52;
  const c = 2 * Math.PI * r;
  const band: RiskBand = pct >= 0.66 ? "low" : pct >= 0.4 ? "med" : "high";
  return (
    <div className="relative mx-auto h-[140px] w-[140px]" role="img" aria-label={`Health score ${Math.round(pct * 100)} out of 100`}>
      <svg width="140" height="140" viewBox="0 0 140 140" className="-rotate-90">
        <circle cx="70" cy="70" r={r} fill="none" className="stroke-ink-700" strokeWidth="10" />
        <circle
          cx="70"
          cy="70"
          r={r}
          fill="none"
          className={`${BAND_STROKE[band]} transition-[stroke-dashoffset] duration-700`}
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={c * (1 - pct)}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className={`font-mono text-3xl font-semibold ${BAND_TEXT[band]}`}>{Math.round(pct * 100)}</span>
        <span className="text-xs text-slate-500">{label}</span>
      </div>
    </div>
  );
}

export function StatTile({
  label,
  value,
  hint,
  tone = "default",
}: {
  label: string;
  value: ReactNode;
  hint?: string;
  tone?: "default" | "good" | "bad";
}) {
  const toneCls = tone === "good" ? "text-risk-low" : tone === "bad" ? "text-risk-high" : "text-slate-100";
  return (
    <div className="rounded-lg border border-line bg-ink-900 p-4">
      <div className="text-xs text-slate-500">{label}</div>
      <div className={`mt-1 font-mono text-lg font-medium ${toneCls}`}>{value}</div>
      {hint && <div className="mt-0.5 text-xs text-slate-500">{hint}</div>}
    </div>
  );
}

export function StatusDot({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span className="inline-flex items-center gap-2 text-xs text-slate-400">
      <span className={`h-2 w-2 rounded-full ${ok ? "bg-risk-low" : "bg-risk-high"}`} aria-hidden />
      {label}
    </span>
  );
}

export function Skeleton({ className = "" }: { className?: string }) {
  return <div className={`skeleton rounded-md ${className}`} aria-hidden />;
}

export function EmptyState({ icon, title, hint }: { icon: ReactNode; title: string; hint?: string }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-lg border border-dashed border-line px-6 py-16 text-center">
      <div className="text-slate-600">{icon}</div>
      <div className="mt-3 text-sm font-medium text-slate-300">{title}</div>
      {hint && <div className="mt-1 max-w-sm text-xs text-slate-500">{hint}</div>}
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex items-center justify-between gap-3 rounded-md border border-risk-high/30 bg-risk-high/10 px-4 py-3 text-sm text-risk-high">
      <span>{message}</span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="rounded-md border border-risk-high/40 px-3 py-1 text-xs font-medium hover:bg-risk-high/10">
          Retry
        </button>
      )}
    </div>
  );
}
