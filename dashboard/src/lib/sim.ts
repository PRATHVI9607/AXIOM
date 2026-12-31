// sim.ts — force simulation with Barnes-Hut repulsion (O(n log n)), alpha cutoff, and a spatial grid for hit-testing.
export type Link = readonly [number, number];

interface Cell {
  x0: number;
  y0: number;
  size: number;
  n: number;
  cx: number;
  cy: number;
  point: number; // index when leaf with a single point, else -1
  kids: (Cell | null)[] | null;
}

const THETA2 = 0.81;
const MAX_DEPTH = 32;

function newCell(x0: number, y0: number, size: number): Cell {
  return { x0, y0, size, n: 0, cx: 0, cy: 0, point: -1, kids: null };
}

export class Simulation {
  readonly x: Float64Array;
  readonly y: Float64Array;
  private readonly vx: Float64Array;
  private readonly vy: Float64Array;
  /** Pull toward the centre per node: orphans get a stronger pull so they ring the graph, not fly off. */
  private readonly gravity: Float64Array;
  alpha = 1;
  /** Bumped every tick so callers can invalidate derived structures (hit grid). */
  version = 0;

  constructor(
    readonly count: number,
    private readonly links: readonly Link[],
    spread = Math.sqrt(count) * 28,
    private readonly linkDist = 60,
    private readonly minAlpha = 0.02,
  ) {
    this.x = new Float64Array(count);
    this.y = new Float64Array(count);
    this.vx = new Float64Array(count);
    this.vy = new Float64Array(count);
    // Component sizes (union-find): orphans and small islands get a stronger pull to the centre so
    // they sit around the main graph instead of drifting off and shrinking the fitted view.
    const parent = Int32Array.from({ length: count }, (_, i) => i);
    const find = (i: number): number => {
      while (parent[i] !== i) i = parent[i] = parent[parent[i]];
      return i;
    };
    for (const [s, t] of links) parent[find(s)] = find(t);
    const size = new Uint32Array(count);
    for (let i = 0; i < count; i++) size[find(i)]++;
    this.gravity = Float64Array.from({ length: count }, (_, i) => {
      const n = size[find(i)];
      return n === 1 ? 0.02 : n < 20 ? 0.012 : 0.003;
    });
    for (let i = 0; i < count; i++) {
      const a = Math.random() * Math.PI * 2;
      const r = Math.sqrt(Math.random()) * spread;
      this.x[i] = Math.cos(a) * r;
      this.y[i] = Math.sin(a) * r;
    }
  }

  /** Start from known positions (kept across a graph change); a new node starts beside a known neighbour. */
  restore(known: (i: number) => readonly [number, number] | undefined): void {
    const placed = new Uint8Array(this.count);
    for (let i = 0; i < this.count; i++) {
      const p = known(i);
      if (!p) continue;
      [this.x[i], this.y[i]] = p;
      placed[i] = 1;
    }
    let any = false;
    for (const [s, t] of this.links) {
      if (placed[s] === placed[t]) continue;
      const [from, to] = placed[s] ? [s, t] : [t, s];
      this.x[to] = this.x[from] + Math.random() * 40 - 20;
      this.y[to] = this.y[from] + Math.random() * 40 - 20;
      placed[to] = 1;
      any = true;
    }
    if (any || placed.some(Boolean)) this.alpha = 0.3; // settle gently instead of reshuffling
  }

  get active(): boolean {
    return this.alpha > this.minAlpha;
  }

  /** Advance one step; returns whether the simulation is still active. */
  tick(): boolean {
    if (!this.active) return false;
    this.alpha *= 0.985;
    const { x, y, vx, vy, count, alpha, gravity } = this;
    const root = this.build();
    for (let i = 0; i < count; i++) this.repel(root, i, alpha);
    for (const [s, t] of this.links) {
      let dx = x[t] - x[s];
      let dy = y[t] - y[s];
      const d = Math.hypot(dx, dy) || 0.01;
      const f = ((d - this.linkDist) * 0.03 * alpha) / d;
      dx *= f;
      dy *= f;
      vx[s] += dx;
      vy[s] += dy;
      vx[t] -= dx;
      vy[t] -= dy;
    }
    for (let i = 0; i < count; i++) {
      vx[i] -= x[i] * gravity[i];
      vy[i] -= y[i] * gravity[i];
      x[i] += vx[i] *= 0.82;
      y[i] += vy[i] *= 0.82;
    }
    this.version++;
    return this.active;
  }

  private build(): Cell {
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (let i = 0; i < this.count; i++) {
      minX = Math.min(minX, this.x[i]);
      maxX = Math.max(maxX, this.x[i]);
      minY = Math.min(minY, this.y[i]);
      maxY = Math.max(maxY, this.y[i]);
    }
    const root = newCell(minX, minY, Math.max(maxX - minX, maxY - minY, 1) + 1);
    for (let i = 0; i < this.count; i++) this.insert(root, i, 0);
    return root;
  }

  private insert(cell: Cell, i: number, depth: number): void {
    cell.cx = (cell.cx * cell.n + this.x[i]) / (cell.n + 1);
    cell.cy = (cell.cy * cell.n + this.y[i]) / (cell.n + 1);
    cell.n++;
    if (cell.n === 1) {
      cell.point = i;
      return;
    }
    if (depth >= MAX_DEPTH) return; // coincident points: stays an aggregate leaf
    if (!cell.kids) {
      cell.kids = [null, null, null, null];
      const displaced = cell.point;
      cell.point = -1;
      if (displaced >= 0) this.insert(this.child(cell, displaced), displaced, depth + 1);
    }
    this.insert(this.child(cell, i), i, depth + 1);
  }

  private child(cell: Cell, i: number): Cell {
    const half = cell.size / 2;
    const qx = this.x[i] >= cell.x0 + half ? 1 : 0;
    const qy = this.y[i] >= cell.y0 + half ? 1 : 0;
    return (cell.kids![qy * 2 + qx] ??= newCell(cell.x0 + qx * half, cell.y0 + qy * half, half));
  }

  private repel(cell: Cell, i: number, alpha: number): void {
    if (cell.n === 0) return;
    const dx = this.x[i] - cell.cx;
    const dy = this.y[i] - cell.cy;
    const d2 = dx * dx + dy * dy;
    const inside =
      this.x[i] >= cell.x0 && this.x[i] <= cell.x0 + cell.size && this.y[i] >= cell.y0 && this.y[i] <= cell.y0 + cell.size;
    if (cell.kids !== null && (inside || (cell.size * cell.size) / (d2 || 1e-6) >= THETA2)) {
      for (const k of cell.kids) if (k) this.repel(k, i, alpha);
      return;
    }
    if (cell.n === 1 && cell.point === i) return;
    const dd = d2 || 0.01;
    const d = Math.sqrt(dd);
    const f = (900 * alpha * cell.n) / dd;
    this.vx[i] += (dx / d || Math.random() - 0.5) * f;
    this.vy[i] += (dy / d || Math.random() - 0.5) * f;
  }
}

/** Uniform grid over points for O(1) nearest-hit queries. */
export class HitGrid {
  private readonly cells = new Map<number, number[]>();
  constructor(
    xs: Float64Array,
    ys: Float64Array,
    private readonly cell = 24,
  ) {
    for (let i = 0; i < xs.length; i++) {
      const key = this.key(Math.floor(xs[i] / cell), Math.floor(ys[i] / cell));
      const bucket = this.cells.get(key);
      if (bucket) bucket.push(i);
      else this.cells.set(key, [i]);
    }
  }

  private key(cx: number, cy: number): number {
    return cx * 100_003 + cy;
  }

  /** Nearest point within `radius` (world units) of (px, py), or -1. radius must be <= cell. */
  nearest(xs: Float64Array, ys: Float64Array, px: number, py: number, radius: number): number {
    const cx = Math.floor(px / this.cell);
    const cy = Math.floor(py / this.cell);
    let best = -1;
    let bestD = radius * radius;
    for (let ox = -1; ox <= 1; ox++) {
      for (let oy = -1; oy <= 1; oy++) {
        for (const i of this.cells.get(this.key(cx + ox, cy + oy)) ?? []) {
          const d = (xs[i] - px) ** 2 + (ys[i] - py) ** 2;
          if (d <= bestD) {
            bestD = d;
            best = i;
          }
        }
      }
    }
    return best;
  }
}
