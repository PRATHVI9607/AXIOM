// BreakIt.tsx — makes the selected function fail in a copy of the project and lists what really fails with it.
import { useState } from "react";
import type { BreakRow } from "../api";
import { useApp } from "../context";
import { TIP } from "../lib/glossary";
import { MoreButton } from "./FunctionPanel";
import { ErrorState, InfoTip } from "./ui";

const STEP = 25;

function Rows({ title, rows, tone }: { title: string; rows: BreakRow[]; tone: string }) {
  const { openFunction } = useApp();
  const [shown, setShown] = useState(STEP);
  return (
    <div>
      <h4 className={`mb-1 text-xs ${tone}`}>
        {title} ({rows.length})
      </h4>
      <ul aria-label={title} className="space-y-1">
        {rows.slice(0, shown).map((r) => (
          <li key={r.function_id}>
            <button type="button" onClick={() => openFunction(r.function_id)} className="block w-full break-all rounded-md border border-line bg-ink-850 p-2 text-left font-mono text-xs text-slate-200 hover:border-accent">
              {r.function}
              <span className="block text-[11px] text-slate-400">
                {r.file}:{r.line}
              </span>
            </button>
          </li>
        ))}
      </ul>
      <MoreButton shown={Math.min(shown, rows.length)} total={rows.length} onMore={() => setShown((n) => n + STEP)} />
    </div>
  );
}

export default function BreakIt({ fid }: { fid: string }) {
  const { breaker } = useApp();
  const mine = breaker.fid === fid;
  const result = mine ? breaker.result : null;
  return (
    <section aria-label="Break it" className="space-y-2">
      <h3 className="flex items-center gap-2 text-xs text-slate-300">
        What really breaks
        <InfoTip label="Break it">{TIP.breakIt}</InfoTip>
      </h3>
      <button type="button" onClick={() => breaker.start(fid)} disabled={breaker.busy} className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-fg disabled:opacity-60">
        {breaker.busy ? (mine ? "Breaking..." : "Breaking another function...") : "Break it"}
      </button>
      {mine && breaker.busy && (
        <p role="status" className="text-xs text-slate-400">
          Testing a copy of your project: {breaker.progress}
        </p>
      )}
      {mine && breaker.error && <ErrorState message={breaker.error} />}
      {result && (
        <div className="space-y-3">
          <p className="text-xs text-slate-300">
            {result.tests_run} tests run it, {result.tests_failed.length} of them fail with it. Your files were not changed.
          </p>
          {!result.complete && (
            <p role="alert" className="rounded-md border border-risk-med/40 bg-ink-850 p-2 text-xs text-risk-med">
              Incomplete: {result.hung ? "the tests hung" : `stopped after ${result.rounds} broken runs`}. More callers may break than listed here.
            </p>
          )}
          <Rows title="Breaks with it (seen)" rows={result.breaks} tone="text-risk-crit" />
          <Rows title="Calls it and copes (seen)" rows={result.copes} tone="text-slate-300" />
          <Rows title="May break: predicted, no test showed it" rows={result.possible} tone="text-slate-400" />
        </div>
      )}
    </section>
  );
}
