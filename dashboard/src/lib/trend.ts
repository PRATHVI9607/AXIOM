// trend.ts — pure helpers for the health trend: sparkline path, signed delta text, aria summary.
export interface HistoryPoint {
  score: number;
  version?: number;
  created_at?: string;
}

/** Polyline `points` string normalised to min/max of the data inside a w*h box with padding. */
export function sparklinePoints(values: number[], w = 120, h = 32, pad = 3): string {
  if (values.length < 2) return "";
  const min = Math.min(...values);
  const span = Math.max(...values) - min || 1; // flat series: avoid divide-by-zero
  const step = (w - 2 * pad) / (values.length - 1);
  return values
    .map((v, i) => `${(pad + i * step).toFixed(1)},${(h - pad - ((v - min) / span) * (h - 2 * pad)).toFixed(1)}`)
    .join(" ");
}

/** Signed, arrow-prefixed delta in score points (0..1 scale shown as 0.00); null when there is no change. */
export function formatDelta(d: number | undefined): { arrow: string; text: string; dir: "up" | "down" } | null {
  if (!d || Math.abs(d) < 0.005) return null;
  return d > 0 ? { arrow: "▲", text: `+${d.toFixed(2)}`, dir: "up" } : { arrow: "▼", text: `${d.toFixed(2)}`, dir: "down" };
}

export function trendSummary(score: number, d7: number | undefined): string {
  const d = formatDelta(d7);
  const tail = d ? `${d.dir === "up" ? "up" : "down"} ${Math.abs(d7 ?? 0).toFixed(2)} over 7 days` : "unchanged over 7 days";
  return `Health ${score.toFixed(2)}, ${tail}`;
}
