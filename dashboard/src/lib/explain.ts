// explain.ts — pure helpers turning scores, signals and breakdowns into plain-English reasons and bar rows (shared by all pages).
import { COMPLEXITY_INFO, RUNTIME_INFO, SIGNAL_INFO, signalText, type SignalInfo } from "./glossary";

/** Short reason for a list row: signals if any, else size ("N lines · M branches"). */
export function functionReason(signals: string[], lines: number, branches?: number): string {
  if (signals.length) return signals.map(signalText).join("; ");
  const size = `${lines} ${lines === 1 ? "line" : "lines"}`;
  return branches === undefined ? size : `${size} · ${branches} ${branches === 1 ? "branch" : "branches"}`;
}

export interface BreakdownRow extends SignalInfo {
  key: string;
  value: number;
  /** Share of the total score, 0 to 1 (bar width). */
  share: number;
}

/** Labelled rows, biggest contribution first; zero contributions are dropped. */
export function breakdownRows(breakdown: Record<string, number>, lines: number, branches?: number): BreakdownRow[] {
  const total = Object.values(breakdown).reduce((n, v) => n + v, 0);
  const info = (key: string): SignalInfo => {
    if (key === "complexity") {
      const b = branches === undefined ? "" : `, ${branches} branches`;
      return { ...COMPLEXITY_INFO, why: `Size/branching: ${lines} lines${b}. ${COMPLEXITY_INFO.why}` };
    }
    if (key === "runtime") return RUNTIME_INFO;
    return SIGNAL_INFO[key] ?? { title: signalText(key), why: "A risky pattern was matched in this function.", fix: "Review the matched lines." };
  };
  return Object.entries(breakdown)
    .filter(([, v]) => v > 0.0005)
    .sort((a, b) => b[1] - a[1])
    .map(([key, value]) => ({ key, value, share: total > 0 ? value / total : 0, ...info(key) }));
}
