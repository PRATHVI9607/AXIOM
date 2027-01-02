// ForceGraph.tsx — canvas intent graph (neutral nodes sized by degree, risk colour only where it matters, hover focus, labels).
// The simulation is built only when nodes/edges change; selection and highlight are read from refs so they never restart it.
import { useCallback, useEffect, useMemo, useRef } from "react";
import { MinusIcon, PlusIcon, CornersOutIcon } from "@phosphor-icons/react";
import type { GraphEdge, GraphNode } from "../api";
import { HitGrid, Simulation } from "../lib/sim";
import { riskBand } from "../lib/risk";
import { token, useTheme } from "../lib/theme";

interface Props {
  nodes: GraphNode[];
  edges: GraphEdge[];
  selectedId: string | null;
  highlightNodes: ReadonlySet<string>;
  highlightEdges: ReadonlySet<string>;
  /** The highlight was seen to break, not predicted: draw it red. */
  broken: boolean;
  onSelect: (id: string) => void;
}

interface View {
  k: number;
  tx: number;
  ty: number;
}

const palette = () => ({
  node: { low: token("node"), med: token("fill-med"), high: token("fill-high"), crit: token("fill-crit") },
  accent: token("accent"),
  broken: token("fill-crit"),
  text: token("fg"),
  textDim: token("fg-2"),
  halo: token("ink-900"),
});
const FOCUS_FADE = 0.85; // non-neighbours drop to 15% opacity at full focus

export const edgeKey = (a: string, b: string): string => `${a}>${b}`;

export default function ForceGraph({ nodes, edges, selectedId, highlightNodes, highlightEdges, broken, onSelect }: Props) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const movedRef = useRef(false); // the user panned/zoomed: don't re-frame under them
  const live = useRef({ selectedId, highlightNodes, highlightEdges, broken, onSelect });
  live.current = { selectedId, highlightNodes, highlightEdges, broken, onSelect };
  const theme = useTheme();
  const colors = useRef<ReturnType<typeof palette> | null>(null);
  const view = useRef<View>({ k: 1, tx: 0, ty: 0 });
  const drawRef = useRef<() => void>(() => undefined);
  const fitRef = useRef<() => void>(() => undefined);
  const positions = useRef(new Map<string, readonly [number, number]>()); // survives expand-on-click

  const model = useMemo(() => {
    const index = new Map(nodes.map((n, i) => [n.id, i]));
    const deg = new Uint16Array(nodes.length);
    const links: [number, number][] = [];
    const dashed: boolean[] = []; // per link: guessed edges are drawn dashed
    for (const e of edges) {
      const s = index.get(e.source);
      const t = index.get(e.target);
      if (s === undefined || t === undefined) continue;
      links.push([s, t]);
      dashed.push(e.confidence === "guess" || e.confidence === "may");
      deg[s]++;
      deg[t]++;
    }
    const start = new Int32Array(nodes.length + 1);
    for (const [a, b] of links) {
      start[a + 1]++;
      start[b + 1]++;
    }
    for (let i = 0; i < nodes.length; i++) start[i + 1] += start[i];
    const fill = start.slice(0, nodes.length);
    const adj = new Int32Array(start[nodes.length]);
    for (const [a, b] of links) {
      adj[fill[a]++] = b;
      adj[fill[b]++] = a;
    }
    // Highest degree first, so hubs win label collisions.
    const byDeg = Array.from(nodes, (_, i) => i).sort((a, b) => deg[b] - deg[a]);
    return { index, deg, links, dashed, hasDashed: dashed.includes(true), start, adj, byDeg };
  }, [nodes, edges]);

  // Redraw (cheap) when selection/highlight change; no simulation restart.
  useEffect(() => drawRef.current(), [selectedId, highlightNodes, highlightEdges, broken]);
  useEffect(() => {
    colors.current = palette();
    drawRef.current();
  }, [theme]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !wrap || !ctx) return;
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const sim = new Simulation(nodes.length, model.links);
    sim.restore((i) => positions.current.get(nodes[i].id));
    const kept = nodes.some((n) => positions.current.has(n.id));
    if (!kept) movedRef.current = false; // a different graph: frame it again
    let grid: HitGrid | null = null;
    let gridVersion = -1;
    let hover = -1;
    let raf = 0;
    let w = 1;
    let h = 1;
    let dpr = 1;
    let fitted = kept;
    let disposed = false;

    // zoomed in, nodes spread out instead of growing into each other
    const radius = (i: number) => (2.5 + Math.sqrt(model.deg[i]) * 1.5) / Math.max(1, view.current.k / 1.8);
    const near = new Uint8Array(nodes.length);
    let focus = 0; // 0..1 eased strength of the hover neighbourhood focus
    let focusNode = -1;

    const draw = () => {
      raf = 0;
      const v = view.current;
      const { selectedId: sel, highlightNodes: hn, highlightEdges: he, broken: red } = live.current;
      const ink = (colors.current ??= palette());
      const mark = red ? ink.broken : ink.accent;
      const target = hover >= 0 ? 1 : 0;
      if (hover >= 0 && hover !== focusNode) {
        focusNode = hover;
        near.fill(0);
        near[hover] = 1;
        for (let j = model.start[hover]; j < model.start[hover + 1]; j++) near[model.adj[j]] = 1;
      }
      if (focus !== target) focus = reduced ? target : Math.abs(target - focus) < 0.05 ? target : focus + (target - focus) * 0.25;
      if (focus === 0 && target === 0) focusNode = -1;
      const f = focusNode >= 0 ? focus : 0;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);
      ctx.setTransform(dpr * v.k, 0, 0, dpr * v.k, dpr * v.tx, dpr * v.ty);
      const x0 = -v.tx / v.k - 20;
      const y0 = -v.ty / v.k - 20;
      const x1 = x0 + w / v.k + 40;
      const y1 = y0 + h / v.k + 40;
      const blast = hn.size > 0;
      const offscreen = (s: number, t: number) =>
        (sim.x[s] < x0 && sim.x[t] < x0) || (sim.x[s] > x1 && sim.x[t] > x1) || (sim.y[s] < y0 && sim.y[t] < y0) || (sim.y[s] > y1 && sim.y[t] > y1);
      const stroke = (pred: (s: number, t: number) => boolean, color: string, width: number, alpha = 1) => {
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = color;
        ctx.lineWidth = width / v.k;
        for (const dashed of model.hasDashed ? [false, true] : [false]) {
          ctx.setLineDash(dashed ? [4 / v.k, 3 / v.k] : []);
          ctx.beginPath();
          for (let l = 0; l < model.links.length; l++) {
            const [s, t] = model.links[l];
            if (model.dashed[l] !== dashed) continue;
            if (!pred(s, t) || offscreen(s, t)) continue;
            ctx.moveTo(sim.x[s], sim.y[s]);
            ctx.lineTo(sim.x[t], sim.y[t]);
          }
          ctx.stroke();
        }
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
      };
      const isFocusEdge = (s: number, t: number) => f > 0 && (s === focusNode || t === focusNode);
      const baseA = (blast ? 0.15 : 0.45) * (1 - FOCUS_FADE * f);
      stroke((s, t) => !isFocusEdge(s, t), ink.node.low, 1, baseA);
      if (f > 0) stroke(isFocusEdge, ink.text, 1, 0.17 + 0.6 * f);
      if (he.size > 0) stroke((s, t) => he.has(edgeKey(nodes[s].id, nodes[t].id)), mark, 2);

      const labels: number[] = [];
      for (let i = 0; i < nodes.length; i++) {
        const px = sim.x[i];
        const py = sim.y[i];
        if (px < x0 || px > x1 || py < y0 || py > y1) continue;
        const n = nodes[i];
        const band = riskBand(n.risk_score);
        const emphasized = n.id === sel || hn.has(n.id);
        let alpha = blast && !emphasized ? 0.25 : 1;
        if (f > 0 && !near[i]) alpha *= 1 - FOCUS_FADE * f;
        const r = radius(i) + (emphasized ? 1.5 / v.k : 0);
        const color = ink.node[band];
        const risky = band !== "low";
        ctx.fillStyle = color;
        ctx.globalAlpha = alpha * (risky ? 1 : 0.85);
        ctx.beginPath();
        ctx.arc(px, py, r, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = alpha;
        if (n.id === sel) {
          ctx.strokeStyle = ink.accent;
          ctx.lineWidth = 2 / v.k;
          ctx.beginPath();
          ctx.arc(px, py, r + 4 / v.k, 0, Math.PI * 2);
          ctx.stroke();
        } else if (hn.has(n.id)) {
          ctx.strokeStyle = mark;
          ctx.lineWidth = (red ? 3 : 1.5) / v.k;
          ctx.beginPath();
          ctx.arc(px, py, r + 1.5 / v.k, 0, Math.PI * 2);
          ctx.stroke();
        } else if (i === hover) {
          ctx.strokeStyle = ink.text;
          ctx.lineWidth = 1.5 / v.k;
          ctx.beginPath();
          ctx.arc(px, py, r + 1.5 / v.k, 0, Math.PI * 2);
          ctx.stroke();
        }
        if (alpha > 0.5 && (n.id === sel || i === hover || (f > 0.5 && near[i]) || (emphasized && v.k > 0.6))) labels.push(i);
      }
      // Hubs next, only when zoomed in; the overlap check below drops the rest.
      const minDeg = v.k > 2.2 ? 0 : v.k > 1.4 ? 1 : v.k > 0.9 ? 3 : Infinity;
      if (minDeg < Infinity && f === 0) {
        const seen = new Set(labels);
        for (const i of model.byDeg) {
          if (model.deg[i] < minDeg) break;
          if (!seen.has(i) && sim.x[i] >= x0 && sim.x[i] <= x1 && sim.y[i] >= y0 && sim.y[i] <= y1 && labels.length < 160) labels.push(i);
        }
      }
      ctx.globalAlpha = 1;
      // labels in screen pixels: text scaled by the zoom gets uneven letter spacing
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.font = '12px "Geist Sans", system-ui, sans-serif';
      ctx.lineJoin = "round";
      ctx.lineWidth = 3;
      ctx.strokeStyle = ink.halo;
      const placed: [number, number, number, number][] = [];
      const lh = 13;
      for (const i of labels) {
        const label = nodes[i].label;
        const tx = sim.x[i] * v.k + v.tx + radius(i) * v.k + 8;
        const ty = sim.y[i] * v.k + v.ty + 4;
        const tw = ctx.measureText(label).width;
        if (placed.some(([a, b, c, d]) => tx < c && tx + tw > a && ty - lh < d && ty > b)) continue;
        placed.push([tx, ty - lh, tx + tw, ty]);
        ctx.strokeText(label, tx, ty);
        ctx.fillStyle = i === hover || nodes[i].id === sel ? ink.text : ink.textDim;
        ctx.fillText(label, tx, ty);
      }
      if (f !== target) schedule(); // keep easing until the focus fade settles
    };
    const schedule = () => {
      if (!raf) raf = requestAnimationFrame(draw);
    };
    drawRef.current = schedule;

    const fit = () => {
      if (!nodes.length) return;
      // Frame the 2nd..98th percentile: a few far-flung nodes must not shrink everything else.
      const xs = Float64Array.from(sim.x).sort();
      const ys = Float64Array.from(sim.y).sort();
      const q = (arr: Float64Array, p: number) => arr[p < 0.5 ? Math.floor(p * (arr.length - 1)) : Math.ceil(p * (arr.length - 1))];
      const a = q(xs, 0.02);
      const c = q(xs, 0.98);
      const b = q(ys, 0.02);
      const d = q(ys, 0.98);
      if (!isFinite(a)) return;
      const k = Math.min(8, Math.max(0.05, Math.min(Math.max(w - 200, w / 2) / (c - a || 1), Math.max(h - 160, h / 2) / (d - b || 1))));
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

    // Layout runs in ~10 ms slices so it never blocks input; reduced motion only draws the result.
    const loop = () => {
      if (disposed) return;
      const t0 = performance.now();
      let active = true;
      do active = sim.tick();
      while (active && performance.now() - t0 < 10);
      if (!reduced) {
        if (!fitted && sim.alpha < 0.5) {
          fit();
          fitted = true;
        }
        draw();
      }
      if (active) requestAnimationFrame(loop);
      else {
        if (!movedRef.current) fit(); // final layout: re-frame unless the user panned/zoomed
        fitted = true;
        wrap.dataset.layout = "done";
      }
    };
    wrap.dataset.layout = "running";
    requestAnimationFrame(loop);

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
        if (drag.moved >= 4) movedRef.current = true;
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
      movedRef.current = true;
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
      disposed = true; // stops any pending loop iteration
      positions.current = new Map(nodes.map((n, i) => [n.id, [sim.x[i], sim.y[i]] as const]));
      ro.disconnect();
      canvas.removeEventListener("pointerdown", onDown);
      canvas.removeEventListener("pointermove", onMove);
      canvas.removeEventListener("pointerup", onUp);
      canvas.removeEventListener("wheel", onWheel);
      drawRef.current = () => undefined;
    };
  }, [nodes, model]);

  const zoom = useCallback((f: number) => {
    movedRef.current = true;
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
    <div ref={wrapRef} className="relative h-[calc(100dvh-17rem)] min-h-[480px] overflow-hidden rounded-xl border border-line bg-ink-900">
      <canvas
        ref={canvasRef}
        data-testid="graph-canvas"
        role="img"
        aria-label={`Intent graph with ${nodes.length} functions. Use the list in the side panel to select a function by keyboard.`}
        className="block h-full w-full cursor-grab touch-none"
      />
      <ul aria-label="Graph legend" className="absolute bottom-3 left-3 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md bg-ink-950/80 px-3 py-1.5 text-[12px] text-fg-2">
        {[
          ["Low", "bg-node"],
          ["Medium", "bg-fill-med"],
          ["High", "bg-fill-high"],
          ["Critical", "bg-fill-crit"],
        ].map(([label, bg]) => (
          <li key={label} className="inline-flex items-center gap-1.5">
            <span className={`h-2 w-2 rounded-full ${bg}`} aria-hidden />
            {label}
          </li>
        ))}
        <li className="text-muted">Bigger: more connections</li>
        <li className="text-muted">Dashed: guessed call</li>
      </ul>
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
            className="grid h-8 w-8 place-items-center rounded-md border border-line bg-ink-850 text-fg-2 hover:bg-ink-800"
          >
            {b.icon}
          </button>
        ))}
      </div>
    </div>
  );
}
