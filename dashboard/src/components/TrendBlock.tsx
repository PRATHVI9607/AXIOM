// TrendBlock.tsx — health sparkline (hand-rolled SVG) plus 7d/30d delta chips; empty message under 2 points.
import { formatDelta, sparklinePoints, trendSummary } from "../lib/trend";
import type { HealthScore } from "../api";

function Chip({ label, value }: { label: string; value?: number }) {
  const d = formatDelta(value);
  if (!d) return null;
  return (
    <span className={`rounded border border-line px-1.5 py-0.5 ${d.dir === "up" ? "text-risk-low" : "text-risk-high"}`}>
      <span aria-hidden="true">{d.arrow}</span> {d.text} <span className="text-slate-500">{label}</span>
      <span className="sr-only">{d.dir === "up" ? " improved" : " declined"}</span>
    </span>
  );
}

export function TrendBlock({ score }: { score: HealthScore }) {
  const pts = (score.history ?? []).map((p) => p.score);
  if (pts.length < 2) return <p className="mt-2 text-center text-xs text-slate-500">Trend appears after the next analysis</p>;
  return (
    <div className="mt-2 flex flex-col items-center gap-2">
      <svg
        role="img"
        aria-label={trendSummary(score.current_score, score.trend_7d)}
        viewBox="0 0 120 32"
        className="h-8 w-[120px] text-slate-400"
      >
        <polyline points={sparklinePoints(pts)} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round" strokeLinecap="round" />
      </svg>
      <div className="flex gap-2 text-xs">
        <Chip label="7d" value={score.trend_7d} />
        <Chip label="30d" value={score.trend_30d} />
      </div>
    </div>
  );
}
