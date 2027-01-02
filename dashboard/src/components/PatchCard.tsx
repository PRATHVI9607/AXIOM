// PatchCard.tsx — one patch: pattern + line, verified badge, plain-language "what this fixes", and the diff.
import { SealCheckIcon, WarningDiamondIcon } from "@phosphor-icons/react";
import type { PatchOut } from "../api";
import { FIXES, signalTitle, TIP } from "../lib/glossary";
import DiffView from "./DiffView";
import { InfoTip } from "./ui";

export default function PatchCard({ patch: p }: { patch: PatchOut }) {
  const fixes = FIXES[p.pattern] ?? p.description;
  const behaviour = p.test_results?.property_check;
  return (
    <article className="space-y-2 rounded-lg border border-line bg-ink-850 p-4" data-testid="patch">
      <div className="flex items-center justify-between gap-2 text-xs">
        <span className="text-sm font-medium text-fg">
          {signalTitle(p.pattern)}
          {p.line ? <span className="font-normal text-muted"> · line {p.line}</span> : ""}
        </span>
        {p.verified ? (
          <span className="inline-flex items-center gap-1 text-risk-low">
            <SealCheckIcon size={14} weight="bold" aria-hidden /> verified
            <InfoTip label="verified">{TIP.verified}</InfoTip>
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-risk-med">
            <WarningDiamondIcon size={14} weight="bold" aria-hidden /> unverified
          </span>
        )}
      </div>
      {fixes && (
        <p className="text-xs leading-5 text-fg-2">
          <span className="text-muted">What this fixes: </span>
          {fixes}
        </p>
      )}
      {typeof behaviour === "string" && (
        <p className="text-xs text-muted">Behaviour check: {behaviour}</p>
      )}
      <DiffView diff={p.diff ?? `- ${p.original}\n+ ${p.patched}`} />
    </article>
  );
}
