// ForceGraph.tsx — canvas intent graph: Barnes-Hut layout, zoom/pan, grid hit-testing, blast-radius highlight.
// The simulation is built only when nodes/edges change; selection and highlight are read from refs so they never restart it.
import { useCallback, useEffect, useMemo, useRef } from "react";
import { MinusIcon, PlusIcon, CornersOutIcon } from "@phosphor-icons/react";
import type { GraphEdge, GraphNode } from "../api";
import { HitGrid, Simulation } from "../lib/sim";
import { RISK_HEX, riskBand } from "../lib/risk";

interface Props {
  nodes: GraphNode[];
  edges: GraphEdge[];
  selectedId: string | null;
  highlightNodes: ReadonlySet<string>;
  highlightEdges: ReadonlySet<string>;
  onSelect: (id: string) => void;
}

interface View {
  k: number;
  tx: number;
  ty: number;
}

export const edgeKey = (a: string, b: string): string => `${a}>${b}`;

export default function ForceGraph({ nodes, edges, selectedId, highlightNodes, highlightEdges, onSelect }: Props) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const live = useRef({ selectedId, highlightNodes, highlightEdges, onSelect });
  live.current = { selectedId, highlightNodes, highlightEdges, onSelect };
  const view = useRef<View>({ k: 1, tx: 0, ty: 0 });
  const drawRef = useRef<() => void>(() => undefined);
  const fitRef = useRef<() => void>(() => undefined);

  const model = useMemo(() => {
    const index = new Map(nodes.map((n, i) => [n.id, i]));
    const deg = new Uint16Array(nodes.length);
    const links: [number, number][] = [];
    for (const e of edges) {
      const s = index.get(e.source);
      const t = index.get(e.target);
      if (s === undefined || t === undefined) continue;
      links.push([s, t]);
      deg[s]++;
      deg[t]++;
    }
    return { index, deg, links };
  }, [nodes, edges]);

  // Redraw (cheap) when selection/highlight change; no simulation restart.
  useEffect(() => drawRef.current(), [selectedId, highlightNodes, highlightEdges]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !wrap || !ctx) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const sim = new Simulation(nodes.length, model.links);
    let grid: HitGrid | null = null;
    let gridVersion = -1;
    let hover = -1;
    let raf = 0;
    let w = 1;
    let h = 1;
    let dpr = 1;
    let fitted = false;

    const radius = (i: number) => 3 + Math.min(model.deg[i], 8) * 0.6;

    const draw = () => {
      raf = 0;
      const v = view.current;
      const { selectedId: sel, highlightNodes: hn, highlightEdges: he } = live.current;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.setTransform(dpr * v.k, 0, 0, dpr * v.k, dpr * v.tx, dpr * v.ty);
      const x0 = -v.tx / v.k - 20;
      const y0 = -v.ty / v.k - 20;
      const x1 = x0 + w / v.k + 40;
      const y1 = y0 + h / v.k + 40;
      const dim = hn.size > 0;
      ctx.lineWidth = 1 / v.k;
      ctx.strokeStyle = dim ? "rgba(148,163,184,0.08)" : "rgba(148,163,184,0.22)";
      ctx.beginPath();
      for (const [s, t] of model.links) {
        if ((sim.x[s] < x0 && sim.x[t] < x0) || (sim.x[s] > x1 && sim.x[t] > x1)) continue;
        if ((sim.y[s] < y0 && sim.y[t] < y0) || (sim.y[s] > y1 && sim.y[t] > y1)) continue;
        ctx.moveTo(sim.x[s], sim.y[s]);
        ctx.lineTo(sim.x[t], sim.y[t]);
      }
      ctx.stroke();
      if (he.size > 0) {
        ctx.strokeStyle = "#38bdf8";
        ctx.lineWidth = 2 / v.k;
        ctx.beginPath();
        for (const [s, t] of model.links) {
          if (he.has(edgeKey(nodes[s].id, nodes[t].id))) {
            ctx.moveTo(sim.x[s], sim.y[s]);
            ctx.lineTo(sim.x[t], sim.y[t]);
          }
        }
        ctx.stroke();
      }
      ctx.font = `${11 / v.k}px "Geist Mono", monospace`;
      for (let i = 0; i < nodes.length; i++) {
        const px = sim.x[i];
        const py = sim.y[i];
        if (px < x0 || px > x1 || py < y0 || py > y1) continue;
        const n = nodes[i];
        const emphasized = n.id === sel || hn.has(n.id);
        const r = radius(i) + (emphasized ? 1.5 : 0);
        ctx.globalAlpha = dim && !emphasized ? 0.3 : 1;
        ctx.fillStyle = RISK_HEX[riskBand(n.risk_score)];
        ctx.beginPath();
        ctx.arc(px, py, r, 0, Math.PI * 2);
        ctx.fill();
        if (n.id === sel || i === hover) {
          ctx.strokeStyle = "#e2e8f0";
          ctx.lineWidth = 2 / v.k;
          ctx.stroke();
        }
        if (n.id === sel || i === hover || (emphasized && v.k > 0.6) || (v.k > 1.6 && model.deg[i] > 1)) {
          ctx.globalAlpha = 1;
          ctx.fillStyle = "#cbd5e1";
          ctx.fillText(n.label, px + r + 3 / v.k, py + 3 / v.k);
        }
      }
      ctx.globalAlpha = 1;
    };
    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(draw);
    };
    drawRef.current = schedule;

    const fit = () => {
      let a = Infinity;
      let b = Infinity;
      let c = -Infinity;
      let d = -Infinity;
      for (let i = 0; i < nodes.length; i++) {
        a = Math.min(a, sim.x[i]);
        c = Math.max(c, sim.x[i]);
        b = Math.min(b, sim.y[i]);
        d = Math.max(d, sim.y[i]);
      }
      if (!isFinite(a)) return;
      const k = Math.min(2, Math.max(0.05, 0.9 * Math.min(w / (c - a || 1), h / (d - b || 1))));
      view.current = { k, tx: w / 2 - ((a + c) / 2) * k, ty: h / 2 - ((b + d) / 2) * k };
      schedule();
    };
    fitRef.current = fit;

    const resize = () => {
      dpr = window.devicePixelRatio || 1;
      w = wrap.clientWidth || 1;
      h = wrap.clientHeight || 1;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      if (!fitted) view.current = { k: 1, tx: w / 2, ty: h / 2 };
      schedule();
    };
    const ro = new ResizeObserver(resize);
    ro.observe(wrap);
    resize();

    const loop = () => {
      const t0 = performance.now();
      let active = true;
      // Spend at most ~10 ms per frame stepping so large graphs stay responsive.
      do active = sim.tick();
      while (active && performance.now() - t0 < 10);
      if (!fitted && sim.alpha < 0.5) {
        fit();
        fitted = true;
      }
      draw();
      if (active) requestAnimationFrame(loop);
      else if (!fitted) {
        fit();
        fitted = true;
      }
    };
    if (reduced) {
      while (sim.tick());
      fit();
      fitted = true;
      schedule();
    } else {
      requestAnimationFrame(loop);
    }

    const pick = (clientX: number, clientY: number): number => {
      const rect = canvas.getBoundingClientRect();
      const v = view.current;
      const wx = (clientX - rect.left - v.tx) / v.k;
      const wy = (clientY - rect.top - v.ty) / v.k;
      if (!grid || gridVersion !== sim.version) {
        grid = new HitGrid(sim.x, sim.y, 24);
        gridVersion = sim.version;
      }
      return grid.nearest(sim.x, sim.y, wx, wy, Math.min(24, 10 / v.k + 3));
    };

    let drag: { x: number; y: number; moved: number } | null = null;
    const onDown = (e: PointerEvent) => {
      canvas.setPointerCapture(e.pointerId);
      drag = { x: e.clientX, y: e.clientY, moved: 0 };
    };
    const onMove = (e: PointerEvent) => {
      if (drag) {
        const dx = e.clientX - drag.x;
        const dy = e.clientY - drag.y;
        drag = { x: e.clientX, y: e.clientY, moved: drag.moved + Math.abs(dx) + Math.abs(dy) };
        view.current = { ...view.current, tx: view.current.tx + dx, ty: view.current.ty + dy };
        schedule();
        return;
      }
      const hit = pick(e.clientX, e.clientY);
      if (hit !== hover) {
        hover = hit;
        canvas.style.cursor = hit >= 0 ? "pointer" : "grab";
        schedule();
      }
    };
    const onUp = (e: PointerEvent) => {
      const wasClick = drag !== null && drag.moved < 4;
      drag = null;
      if (wasClick) {
        const hit = pick(e.clientX, e.clientY);
        if (hit >= 0) live.current.onSelect(nodes[hit].id);
      }
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      const my = e.clientY - rect.top;
      const v = view.current;
      const k = Math.min(8, Math.max(0.03, v.k * Math.exp(-e.deltaY * 0.0015)));
      view.current = { k, tx: mx - ((mx - v.tx) / v.k) * k, ty: my - ((my - v.ty) / v.k) * k };
      schedule();
    };
    canvas.addEventListener("pointerdown", onDown);
    canvas.addEventListener("pointermove", onMove);
    canvas.addEventListener("pointerup", onUp);
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => {
      cancelAnimationFrame(raf);
      sim.alpha = 0; // stops any pending loop iteration from stepping
      ro.disconnect();
      canvas.removeEventListener("pointerdown", onDown);
      canvas.removeEventListener("pointermove", onMove);
      canvas.removeEventListener("pointerup", onUp);
      canvas.removeEventListener("wheel", onWheel);
      drawRef.current = () => undefined;
    };
  }, [nodes, model]);

  const zoom = useCallback((f: number) => {
    const v = view.current;
    const c = canvasRef.current;
    if (!c) return;
    const mx = c.clientWidth / 2;
    const my = c.clientHeight / 2;
    const k = Math.min(8, Math.max(0.03, v.k * f));
    view.current = { k, tx: mx - ((mx - v.tx) / v.k) * k, ty: my - ((my - v.ty) / v.k) * k };
    drawRef.current();
  }, []);

  return (
    <div ref={wrapRef} className="relative h-[640px] overflow-hidden rounded-xl border border-line bg-ink-900">
      <canvas
        ref={canvasRef}
        data-testid="graph-canvas"
        role="img"
        aria-label={`Intent graph with ${nodes.length} functions. Use the list in the side panel to select a function by keyboard.`}
        className="block h-full w-full cursor-grab touch-none"
      />
      <div className="absolute right-3 top-3 flex flex-col gap-1">
        {[
          { label: "Zoom in", icon: <PlusIcon size={14} weight="bold" />, act: () => zoom(1.4) },
          { label: "Zoom out", icon: <MinusIcon size={14} weight="bold" />, act: () => zoom(1 / 1.4) },
          { label: "Fit to view", icon: <CornersOutIcon size={14} weight="bold" />, act: () => fitRef.current() },
        ].map((b) => (
          <button
            key={b.label}
            type="button"
            aria-label={b.label}
            title={b.label}
            onClick={b.act}
            className="grid h-7 w-7 place-items-center rounded-md border border-line bg-ink-850 text-slate-300 hover:bg-ink-800"
          >
            {b.icon}
          </button>
        ))}
      </div>
    </div>
  );
}
