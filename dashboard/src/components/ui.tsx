// ui.tsx — primitives shared by every page: cards, page header, info tooltip, risk badge, gauge, stat tile, states.
import { useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { RISK_LABEL, riskBand, type RiskBand } from "../lib/risk";

export const BAND_TEXT: Record<RiskBand, string> = { crit: "text-risk-crit", high: "text-risk-high", med: "text-risk-med", low: "text-risk-low" };
export const BAND_BG: Record<RiskBand, string> = { crit: "bg-fill-crit", high: "bg-fill-high", med: "bg-fill-med", low: "bg-fill-low" };
const BAND_STROKE: Record<RiskBand, string> = { crit: "stroke-fill-crit", high: "stroke-fill-high", med: "stroke-fill-med", low: "stroke-fill-low" };

/** Secondary and primary buttons. */
export const BTN = "h-9 rounded-md border border-line bg-ink-850 px-3 text-sm text-fg transition-colors hover:border-muted disabled:opacity-60";
export const BTN_PRIMARY = "h-9 rounded-md bg-accent px-3 text-sm font-medium text-accent-fg disabled:opacity-60";

/** Info button + popover (not a title attribute): click, Enter, Space or hover opens; Escape or blur closes. */
export function InfoTip({ label, children }: { label: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const root = useRef<HTMLSpanElement>(null);
  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") setOpen(false);
  };
  return (
    <span
      ref={root}
      className="relative inline-flex"
      onKeyDown={onKey}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onBlur={(e) => {
        if (!root.current?.contains(e.relatedTarget as Node | null)) setOpen(false);
      }}
    >
      <button
        type="button"
        aria-label={`About ${label}`}
        aria-expanded={open}
        aria-describedby={open ? id : undefined}
        onClick={() => setOpen((v) => !v)}
        className="grid h-5 w-5 place-items-center rounded-full border border-line text-[12px] leading-none text-muted transition-colors hover:border-muted hover:text-fg"
      >
        <span aria-hidden>i</span>
      </button>
      {open && (
        <span id={id} role="tooltip" className="absolute left-0 top-full z-30 mt-2 w-72 rounded-lg border border-line bg-ink-900 p-3 text-left font-sans text-xs font-normal text-fg-2 shadow-lg">
          {children}
        </span>
      )}
    </span>
  );
}

/** Page title row: title, one-line description, right-aligned actions. */
export function PageHeader({ title, description, actions }: { title: string; description: string; actions?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold text-fg">{title}</h1>
        <p className="mt-1 text-sm text-muted">{description}</p>
      </div>
      {actions && <div className="flex flex-wrap items-center gap-3">{actions}</div>}
    </header>
  );
}

/** Titled card with a one-line "what this means" subtitle and an optional info tooltip. */
export function Card({
  title,
  subtitle,
  info,
  actions,
  children,
  className = "",
  flush = false,
  testId,
}: {
  title: string;
  subtitle: string;
  info?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
  className?: string;
  flush?: boolean;
  testId?: string;
}) {
  return (
    <section aria-label={title} data-testid={testId} className={`flex min-w-0 flex-col rounded-xl border border-line bg-ink-900 ${className}`}>
      <div className="flex items-start justify-between gap-3 px-5 pb-3 pt-4">
        <div className="min-w-0">
          <h2 className="flex items-center gap-2 text-base font-medium text-fg">
            {title}
            {info && <InfoTip label={title}>{info}</InfoTip>}
          </h2>
          <p className="mt-0.5 text-xs text-muted">{subtitle}</p>
        </div>
        {actions}
      </div>
      <div className={flush ? "flex-1" : "flex-1 px-5 pb-5 empty:pb-1"}>{children}</div>
    </section>
  );
}

/** Color plus text: the band name is always printed next to the score. */
export function RiskBadge({ score }: { score: number }) {
  const band = riskBand(score);
  return (
    <span className="inline-flex items-center gap-2 whitespace-nowrap rounded-md bg-ink-850 px-2 py-1 text-xs">
      <span className={`h-2 w-2 rounded-full ${BAND_BG[band]}`} aria-hidden />
      <span className="font-mono tabular-nums text-fg">{score.toFixed(2)}</span>
      <span className={`font-medium ${BAND_TEXT[band]}`}>{RISK_LABEL[band]}</span>
      <span className="sr-only"> risk</span>
    </span>
  );
}

/** One titled block of the function panel; blocks are told apart by a line and space, not by boxes. */
export function PanelSection({ label, title, info, children }: { label: string; title?: string; info?: ReactNode; children: ReactNode }) {
  return (
    <section aria-label={label} className="space-y-3 border-t border-line pt-5">
      <h3 className="flex items-center gap-2 text-sm font-medium text-fg">
        {title ?? label}
        {info && <InfoTip label={label}>{info}</InfoTip>}
      </h3>
      {children}
    </section>
  );
}

export const healthLabel = (v: number): { text: string; band: RiskBand } =>
  v >= 0.9 ? { text: "Healthy", band: "low" } : v >= 0.7 ? { text: "Fair", band: "med" } : { text: "Needs attention", band: "high" };

export function Gauge({ value }: { value: number }) {
  const pct = Math.max(0, Math.min(1, value));
  const r = 52;
  const c = 2 * Math.PI * r;
  const h = healthLabel(pct);
  return (
    <div className="mx-auto w-[140px]" role="img" aria-label={`Health score ${Math.round(pct * 100)} out of 100, ${h.text}`}>
      <div className="relative h-[140px] w-[140px]">
      <svg width="140" height="140" viewBox="0 0 140 140" className="-rotate-90">
        <circle cx="70" cy="70" r={r} fill="none" className="stroke-ink-700" strokeWidth="10" />
        <circle
          cx="70"
          cy="70"
          r={r}
          fill="none"
          className={`${BAND_STROKE[h.band]} transition-[stroke-dashoffset] duration-700`}
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={c * (1 - pct)}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-4xl font-medium tabular-nums text-fg">{Math.round(pct * 100)}</span>
        <span className="text-xs text-muted">out of 100</span>
      </div>
      </div>
      <div className={`mt-3 text-center text-sm font-medium ${BAND_TEXT[h.band]}`}>{h.text}</div>
    </div>
  );
}

export function StatTile({
  label,
  value,
  hint,
  info,
  tone = "default",
}: {
  label: string;
  value: ReactNode;
  hint?: string;
  info?: ReactNode;
  tone?: "default" | "good" | "bad";
}) {
  const toneCls = tone === "good" ? "text-risk-low" : tone === "bad" ? "text-risk-crit" : "text-fg";
  return (
    <div className="rounded-xl border border-line bg-ink-900 p-4">
      <div className="flex items-center gap-2 text-xs text-muted">
        {label}
        {info && <InfoTip label={label}>{info}</InfoTip>}
      </div>
      <div className={`mt-2 text-2xl font-medium tabular-nums ${toneCls}`}>{value}</div>
      {hint && <div className="mt-1 text-xs text-muted">{hint}</div>}
    </div>
  );
}

export function StatusDot({ ok, label, compact = false }: { ok: boolean; label: string; compact?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2 text-xs text-fg-2">
      <span className={`h-2 w-2 shrink-0 rounded-full ${ok ? "bg-fill-low" : "bg-fill-crit"}`} aria-hidden />
      <span className={compact ? "lg:sr-only" : ""}>{label}</span>
    </span>
  );
}

export function Skeleton({ className = "" }: { className?: string }) {
  return <div className={`skeleton rounded-md ${className}`} aria-hidden />;
}

/** Explains what happened and what to do next; optional action button. */
export function EmptyState({ icon, title, hint, action }: { icon: ReactNode; title: string; hint?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center rounded-xl border border-dashed border-ink-600 px-6 py-12 text-center">
      <div className="text-muted">{icon}</div>
      <div className="mt-3 text-sm font-medium text-fg">{title}</div>
      {hint && <div className="mt-1 max-w-md text-xs leading-5 text-muted">{hint}</div>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div role="alert" className="flex items-center justify-between gap-3 rounded-lg border border-risk-crit/30 bg-risk-crit/10 px-4 py-3 text-sm text-risk-crit">
      <span>{message}</span>
      {onRetry && (
        <button type="button" onClick={onRetry} className="rounded-md border border-risk-crit/40 px-3 py-1 text-xs font-medium transition-colors hover:bg-risk-crit/10">
          Retry
        </button>
      )}
    </div>
  );
}

/** Lead text of a page or tab: what it shows and why it matters, then what to do. */
export function Explainer({ finds, matters, todo }: { finds: string; matters: string; todo: string }) {
  return (
    <div data-testid="explainer" className="max-w-3xl space-y-1 text-sm leading-6 text-fg-2">
      <p>
        {finds} {matters}
      </p>
      <p>
        <span className="font-medium text-fg">What to do:</span> {todo}
      </p>
    </div>
  );
}

/** Reason / confidence / suggested action list revealed by a "Why?" button. */
export function WhyDetails({ id, reason, confidence, action }: { id?: string; reason: string; confidence?: string; action: string }) {
  const rows: [string, string][] = [["Reason", reason], ...(confidence ? [["Confidence", confidence] as [string, string]] : []), ["Suggested action", action]];
  return (
    <dl id={id} className="space-y-1 rounded-lg bg-ink-850 px-3 py-2 text-xs leading-5">
      {rows.map(([k, v]) => (
        <div key={k} className="flex gap-3">
          <dt className="w-28 shrink-0 text-muted">{k}</dt>
          <dd className="min-w-0 text-fg">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

const WHY_BTN = "shrink-0 rounded-md border border-line px-2 py-1 text-xs text-fg-2 transition-colors hover:border-muted hover:text-fg";

/** "Why?" toggle button (controlled by the caller so table rows can render the details in their own row). */
export function WhyButton({ open, onClick, controls }: { open: boolean; onClick: () => void; controls: string }) {
  return (
    <button type="button" aria-expanded={open} aria-controls={controls} onClick={onClick} className={WHY_BTN}>
      Why?
    </button>
  );
}

/** Self-contained "Why?" disclosure for list rows (parent must be a wrapping flex row). */
export function Why(props: { reason: string; confidence?: string; action: string }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <>
      <WhyButton open={open} onClick={() => setOpen((v) => !v)} controls={id} />
      {open && (
        <div className="basis-full">
          <WhyDetails id={id} {...props} />
        </div>
      )}
    </>
  );
}
