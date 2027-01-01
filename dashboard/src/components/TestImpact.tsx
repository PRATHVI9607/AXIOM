// TestImpact.tsx — which tests to run for the selected function: safe or fast selection, run-all warning, test list.
import { useState, type FormEvent } from "react";
import { api, describeError, type ImpactResult } from "../api";
import { MoreButton } from "./FunctionPanel";
import { ErrorState } from "./ui";

const FIELD = "h-8 rounded-md border border-line bg-ink-850 px-2 text-xs text-slate-200";

export default function TestImpact({ projectId, fid }: { projectId: string; fid: string }) {
  const [mode, setMode] = useState<ImpactResult["mode"]>("safe");
  const [base, setBase] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ImpactResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [shown, setShown] = useState(25);

  const find = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.impact(projectId, fid, mode, base.trim()));
    } catch (err) {
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-label="Test impact" className="space-y-2">
      <h3 className="text-xs text-slate-300">Test impact</h3>
      <form onSubmit={(e) => void find(e)} className="flex flex-wrap items-end gap-2">
        <label className="flex flex-col gap-1 text-[11px] text-slate-400">
          Mode
          <select value={mode} onChange={(e) => setMode(e.target.value === "fast" ? "fast" : "safe")} className={FIELD}>
            <option value="safe">Safe</option>
            <option value="fast">Fast</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-[11px] text-slate-400">
          Changes since git ref (optional)
          <input value={base} onChange={(e) => setBase(e.target.value)} placeholder="main" className={`w-44 font-mono ${FIELD}`} />
        </label>
        <button type="submit" disabled={busy} className="h-8 rounded-md bg-accent px-3 text-xs font-medium text-accent-fg disabled:opacity-60">
          {busy ? "Selecting..." : "Find tests"}
        </button>
      </form>
      {error && <ErrorState message={error} />}
      {result && (
        <div className="space-y-2">
          <p data-testid="impact-mode" className="text-[11px] text-slate-400">
            {result.mode === "fast" ? "Fast" : "Safe"} mode.{result.mode_note ? ` ${result.mode_note}` : ""}
          </p>
          {result.run_all && (
            <p role="alert" className="rounded-md border border-risk-med/40 bg-ink-850 p-2 text-xs text-risk-med">
              Run the whole test suite: {result.reason ?? "the selection may be incomplete"}.
            </p>
          )}
          {result.tests.length === 0 ? (
            <p className="text-xs text-slate-400">No tests were selected.</p>
          ) : (
            <ul aria-label="Selected tests" className="space-y-1">
              {result.tests.slice(0, shown).map((t) => (
                <li key={t.node_id} data-testid="impact-test" className="break-all font-mono text-[11px] text-slate-200">
                  {t.node_id}
                </li>
              ))}
            </ul>
          )}
          <MoreButton shown={Math.min(shown, result.tests.length)} total={result.tests.length} onMore={() => setShown((n) => n + 50)} />
        </div>
      )}
    </section>
  );
}
