// risk.ts — risk band thresholds, names and plain-language meaning shared by every view (pure, unit-tested).
export type RiskBand = "crit" | "high" | "med" | "low";

export function riskBand(score: number): RiskBand {
  if (score >= 0.8) return "crit";
  if (score >= 0.6) return "high";
  if (score >= 0.3) return "med";
  return "low";
}

export const RISK_HEX: Record<RiskBand, string> = { crit: "#f87171", high: "#fb923c", med: "#fbbf24", low: "#34d399" };
export const RISK_LABEL: Record<RiskBand, string> = { crit: "Critical", high: "High", med: "Medium", low: "Low" };
export const RISK_RANGE: Record<RiskBand, string> = { crit: "0.80 and up", high: "0.60 to 0.79", med: "0.30 to 0.59", low: "below 0.30" };
export const RISK_NOTE: Record<RiskBand, string> = {
  crit: "Critical: user input reaches a dangerous call.",
  high: "High: risky pattern or very complex code. Review soon.",
  med: "Medium: some risky patterns or complexity. Keep an eye on it.",
  low: "Low: no known risky patterns.",
};
export const BANDS: RiskBand[] = ["crit", "high", "med", "low"];
