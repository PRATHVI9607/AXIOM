// risk.ts — risk band thresholds and colors shared by every view (pure, unit-tested).
export type RiskBand = "low" | "med" | "high";

export function riskBand(score: number): RiskBand {
  if (score >= 0.6) return "high";
  if (score >= 0.3) return "med";
  return "low";
}

export const RISK_HEX: Record<RiskBand, string> = { low: "#34d399", med: "#fbbf24", high: "#f87171" };
export const RISK_LABEL: Record<RiskBand, string> = { low: "low", med: "medium", high: "high" };
