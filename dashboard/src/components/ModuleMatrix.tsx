// ModuleMatrix.tsx — file dependency adjacency-matrix heat-map on a canvas (instability colours), hover tooltip, table fallback.
import { useEffect, useMemo, useRef, useState } from "react";
import type { ModuleEdge, ModuleNode } from "../api";
import { token, useTheme } from "../lib/theme";
import { instabilityColor, matrixCells, orderFiles } from "../lib/insights";

const MAX_PX = 720;
const MAX_CELL = 40;

export default function ModuleMatrix({ nodes, edges }: { nodes: ModuleNode[]; edges: ModuleEdge[] }) {
  const theme = useTheme();
  const [asTable, setAsTable] = useState(false);
  const [hover, setHover] = useState<{ x: number; y: number; text: string } | null>(null);
  const ref = useRef<HTMLCanvasElement>(null);
  const order = useMemo(() => orderFiles(nodes), [nodes]);
  const cells = useMemo(() => matrixCells(order, edges), [order, edges]);
  const cell = Math.min(MAX_CELL, Math.max(2, Math.floor(MAX_PX / Math.max(1, order.length))));
  const size = cell * order.length;
  const maxW = Math.max(1, ...cells.map((c) => c.weight));
  const dependsOn = useMemo(() => {
    const m = new Map<string, string[]>();
    for (const e of edges) m.set(e.source, [...(m.get(e.source) ?? []), `${e.target} (${e.weight})`]);
    return m;
  }, [edges]);

  useEffect(() => {
    const ctx = ref.current?.getContext("2d");
    if (!ctx || asTable) return;
    ctx.clearRect(0, 0, size, size);
    ctx.fillStyle = token("ink-850");
    ctx.fillRect(0, 0, size, size);
    for (const c of cells) {
      ctx.globalAlpha = 0.35 + (0.65 * c.weight) / maxW;
      ctx.fillStyle = instabilityColor(order[c.row].instability);
      ctx.fillRect(c.col * cell, c.row * cell, cell, cell);
    }
    ctx.globalAlpha = 1;
  }, [cells, order, cell, size, maxW, asTable, theme]);

  const onMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    const col = Math.floor(((e.clientX - r.left) * size) / r.width / cell);
    const row = Math.floor(((e.clientY - r.top) * size) / r.height / cell);
    const hit = cells.find((c) => c.row === row && c.col === col);
    setHover(hit ? { x: e.clientX - r.left + 12, y: e.clientY - r.top + 12, text: `${order[row].file} → ${order[col].file} (${hit.weight})` } : null);
  };

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3 text-xs text-muted">
        <span className="flex items-center gap-2">
          Relied on by others
          <span aria-hidden className="inline-flex h-2 w-24 overflow-hidden rounded-sm">
            {Array.from({ length: 12 }, (_, i) => (
              <span key={i} className="h-full flex-1" style={{ background: instabilityColor(i / 11) }} />
            ))}
          </span>
          relies on many others
        </span>
        <button type="button" aria-pressed={asTable} onClick={() => setAsTable((v) => !v)} className="rounded-md border border-line px-3 py-1 text-fg-2 hover:border-accent">
          {asTable ? "Show matrix" : "Show as table"}
        </button>
      </div>
      {asTable ? (
        <div className="relative overflow-x-auto rounded-xl border border-line">
          <table aria-label="File dependencies" className="w-full text-left text-xs">
            <thead className="border-b border-line text-muted">
              <tr>
                <th className="px-3 py-2">File</th>
                <th className="px-3 py-2">Functions</th>
                <th className="px-3 py-2">Used by</th>
                <th className="px-3 py-2">Uses</th>
                <th className="px-3 py-2">Instability</th>
                <th className="px-3 py-2">Depends on</th>
              </tr>
            </thead>
            <tbody>
              {order.map((n) => (
                <tr key={n.file} className="border-b border-line/60 align-top">
                  <td className="px-3 py-1.5 font-mono text-fg">{n.file}</td>
                  <td className="px-3 py-1.5">{n.functions}</td>
                  <td className="px-3 py-1.5">{n.fan_in}</td>
                  <td className="px-3 py-1.5">{n.fan_out}</td>
                  <td className="px-3 py-1.5 font-mono">{n.instability.toFixed(2)}</td>
                  <td className="px-3 py-1.5 font-mono text-fg-2">
                    {dependsOn.get(n.file)?.join(", ") || "none"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="relative overflow-auto rounded-xl border border-line bg-ink-900 p-3">
          <canvas
            ref={ref}
            data-testid="module-matrix"
            role="img"
            aria-label={`Dependency matrix of ${order.length} files with ${cells.length} dependencies. Use the table view for details.`}
            width={size}
            height={size}
            onMouseMove={onMove}
            onMouseLeave={() => setHover(null)}
          />
          {hover && (
            <div role="tooltip" style={{ left: hover.x + 12, top: hover.y + 12 }} className="pointer-events-none absolute rounded-md border border-line bg-ink-850 px-2 py-1 font-mono text-[12px] text-fg">
              {hover.text}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
