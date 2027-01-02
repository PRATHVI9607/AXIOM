// BreakIt.tsx — makes the selected function fail in a copy of the project and lists what really fails with it.
import { useState } from "react";
import type { BreakRow } from "../api";
import { useApp } from "../context";
import { TIP } from "../lib/glossary";
import { MoreButton } from "./FunctionPanel";
import { BTN_PRIMARY, ErrorState, PanelSection } from "./ui";

const STEP = 25;

function Rows({ title, rows, tone }: { title: string; rows: BreakRow[]; tone: string }) {
  const { openFunction } = useApp();
  const [shown, setShown] = useState(STEP);
  if (rows.length === 0) return null;
  return (
    <div>
      <h4 className={`mb-2 text-xs font-medium ${tone}`}>
        {title} ({rows.length})
      </h4>
      <ul aria-label={title} className="space-y-1">
        {rows.slice(0, shown).map((r) => (
          <li key={r.function_id}>
            <button type="button" onClick={() => openFunction(r.function_id)} className="block w-full break-all rounded-md border border-line px-3 py-2 text-left font-mono text-xs text-fg transition-colors hover:border-muted hover:bg-ink-850">
              {r.function}
              <span className="block text-[12px] text-muted">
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
    <PanelSection label="Break it" title="See what really breaks" info={TIP.breakIt}>
      <p className="text-xs text-fg-2">Makes it fail in a copy of your project and runs your tests there. Your files stay as they are.</p>
      <button type="button" onClick={() => breaker.start(fid)} disabled={breaker.busy} className={BTN_PRIMARY}>
        {breaker.busy ? (mine ? "Breaking..." : "Breaking another function...") : "Break it"}
      </button>
      {mine && breaker.busy && (
        <p role="status" className="text-xs text-muted">
          Testing a copy of your project: {breaker.progress}
        </p>
      )}
      {mine && breaker.error && <ErrorState message={breaker.error} />}
      {result && (
        <div className="space-y-3">
          <p className="text-xs text-fg-2">
            {result.tests_failed.length} of the {result.tests_run} tests that run it failed with it.
          </p>
          {!result.complete && (
            <p role="alert" className="rounded-md border border-risk-med/40 bg-ink-850 p-2 text-xs text-risk-med">
              Incomplete: {result.hung ? "the tests hung" : `stopped after ${result.rounds} broken runs`}. More callers may break than listed here.
            </p>
          )}
          {result.breaks.length === 0 && <p className="text-xs text-fg-2">No caller broke.</p>}
          <Rows title="Broke with it" rows={result.breaks} tone="text-risk-crit" />
          <Rows title="Called it and kept working" rows={result.copes} tone="text-fg-2" />
          <Rows title="Might break, no test showed it" rows={result.possible} tone="text-muted" />
        </div>
      )}
    </PanelSection>
  );
}
