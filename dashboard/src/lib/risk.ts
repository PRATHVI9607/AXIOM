// risk.ts — risk band thresholds, names and plain-language meaning shared by every view (pure, unit-tested).
export type RiskBand = "crit" | "high" | "med" | "low";

export function riskBand(score: number): RiskBand {
  if (score >= 0.85) return "crit";
  if (score >= 0.7) return "high";
  if (score >= 0.4) return "med";
  return "low";
}

export const RISK_LABEL: Record<RiskBand, string> = { crit: "Critical", high: "High", med: "Medium", low: "Low" };
export const RISK_RANGE: Record<RiskBand, string> = { crit: "0.85 and up", high: "0.70 to 0.84", med: "0.40 to 0.69", low: "below 0.40" };
export const RISK_NOTE: Record<RiskBand, string> = {
  crit: "User input reaches a dangerous call.",
  high: "A risky pattern. From 0.70 the CI check fails.",
  med: "Some risky patterns or complex code. Keep an eye on it.",
  low: "No known risky patterns.",
};
export const BANDS: RiskBand[] = ["crit", "high", "med", "low"];
