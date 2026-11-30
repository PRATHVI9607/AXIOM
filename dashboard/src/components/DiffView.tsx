// DiffView.tsx — unified diff with +/- coloring (color plus the literal +/- glyph, so it is not color-only).
import { classifyDiffLine, type DiffKind } from "../lib/diff";

const CLS: Record<DiffKind, string> = {
  add: "bg-risk-low/10 text-risk-low",
  del: "bg-risk-high/10 text-risk-high",
  hunk: "text-accent",
  meta: "text-slate-500",
  ctx: "text-slate-400",
};

export default function DiffView({ diff }: { diff: string }) {
  return (
    <pre aria-label="Patch diff" className="overflow-x-auto rounded-md border border-line bg-ink-950 py-1 font-mono text-[11px] leading-5">
      {diff.split("\n").map((line, i) => (
        <div key={i} className={`whitespace-pre px-2 ${CLS[classifyDiffLine(line)]}`}>
          {line || " "}
        </div>
      ))}
    </pre>
  );
}
