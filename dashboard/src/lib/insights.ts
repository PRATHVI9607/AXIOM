// insights.ts — pure helpers for the Insights page: matrix ordering, instability colour scale, cycle-edge highlighting, score parts.
import type { CycleSuggestion, ModuleEdge, ModuleNode } from "../api";

export const packageOf = (file: string): string => {
  const i = file.lastIndexOf("/");
  return i < 0 ? "." : file.slice(0, i);
};

/** Files sorted by package then name, so dependencies within a package form diagonal blocks. */
export function orderFiles(nodes: readonly ModuleNode[]): ModuleNode[] {
  return [...nodes].sort((a, b) => packageOf(a.file).localeCompare(packageOf(b.file)) || a.file.localeCompare(b.file));
}

export interface Cell {
  row: number;
  col: number;
  weight: number;
}

/** Edge list -> matrix cells (row = caller file, col = callee file); edges to unknown files are dropped. */
export function matrixCells(order: readonly ModuleNode[], edges: readonly ModuleEdge[]): Cell[] {
  const idx = new Map(order.map((n, i) => [n.file, i]));
  const out: Cell[] = [];
  for (const e of edges) {
    const row = idx.get(e.source);
    const col = idx.get(e.target);
    if (row !== undefined && col !== undefined) out.push({ row, col, weight: e.weight });
  }
  return out;
}

const STOPS: [number, number, number][] = [
  [56, 189, 248], // stable: accent blue
  [251, 191, 36], // mid: amber
  [248, 113, 113], // unstable: red
];

/** Instability 0..1 (clamped) -> rgb() string on a blue -> amber -> red scale. */
export function instabilityColor(i: number): string {
  const t = Math.min(1, Math.max(0, Number.isFinite(i) ? i : 0)) * 2;
  const k = Math.min(1, Math.floor(t));
  const f = t - k;
  const [a, b] = [STOPS[k], STOPS[k + 1]];
  return `rgb(${a.map((v, j) => Math.round(v + (b[j] - v) * f)).join(",")})`;
}

export interface CycleEdge {
  from: string;
  to: string;
  cut: boolean;
  hint?: string;
}

/** Consecutive pairs of the cycle path (closing back to the start), flagged when a suggestion cuts them. */
export function cycleEdges(path: readonly string[], suggestions: readonly CycleSuggestion[]): CycleEdge[] {
  if (path.length < 2) return [];
  return path.map((from, i) => {
    const to = path[(i + 1) % path.length];
    const s = suggestions.find((x) => x.source === from && x.target === to);
    return { from, to, cut: !!s, hint: s?.hint };
  });
}

export interface ScoreParts {
  pagerank: number;
  betweenness: number;
  risk: number;
}

/** Weighted shares of the hotspot score (0.4 pr, 0.3 btw, 0.3 risk) with pr/btw normalised by the column max. */
export function scoreParts(rows: readonly { pagerank: number; betweenness: number; risk_score: number }[]): ScoreParts[] {
  const maxPr = Math.max(0, ...rows.map((r) => r.pagerank));
  const maxBt = Math.max(0, ...rows.map((r) => r.betweenness));
  return rows.map((r) => ({
    pagerank: maxPr > 0 ? (0.4 * r.pagerank) / maxPr : 0,
    betweenness: maxBt > 0 ? (0.3 * r.betweenness) / maxBt : 0,
    risk: 0.3 * r.risk_score,
  }));
}
