// Thin inner lines of the drawings in evolution-animals.ts: fin rays, ribs, scales and hair. Each
// helper takes curves in the same point notation as a part, and returns the strokes of one `detail`
// part, with "|" between them. A stroke grows from its first point, so it starts at the root.

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { sampleCurve } from "./evolution-poses.ts";

const at = (x: number, y: number) => `${x.toFixed(1)} ${y.toFixed(1)}`;
const share = (i: number, count: number) => (count > 1 ? i / (count - 1) : 0.5);

/** A straight stroke, or one that bows out by `bow` of its length (to its left for a plus). */
function stroke(x0: number, y0: number, x1: number, y1: number, bow: number): string {
  if (!bow) return `${at(x0, y0)}* ${at(x1, y1)}*`;
  const [mx, my] = [(x0 + x1) / 2 + (y1 - y0) * bow, (y0 + y1) / 2 - (x1 - x0) * bow];
  return `${at(x0, y0)}* ${at(mx, my)} ${at(x1, y1)}*`;
}

/**
 * Strokes from one curve to another, evenly spaced on both: fin rays, ribs, sail spines, tail
 * rings. `reach` is the part of the way from the first curve to the second that they cover.
 */
export function rays(from: string, to: string, count: number, bow = 0, reach = [0, 1]): string {
  const [a, b] = [sampleCurve(from), sampleCurve(to)];
  return Array.from({ length: count }, (_, i) => {
    const [p, q] = [a(share(i, count)), b(share(i, count))];
    const [dx, dy] = [q.x - p.x, q.y - p.y];
    const [s, e] = [reach[0]!, reach[1]!];
    return stroke(p.x + s * dx, p.y + s * dy, p.x + e * dx, p.y + e * dy, bow);
  }).join("|");
}

/**
 * Round scales between two curves that both run from the head to the tail. Each one is the free
 * edge of a scale that overlaps the next: its ends touch the middle of its neighbours. All are
 * `size` high, so a body that gets thin loses rows and not room.
 */
export function scales(top: string, bottom: string, size: number, deep = 0.75): string {
  const [a, b] = [sampleCurve(top), sampleCurve(bottom)];
  const middle = (u: number) => {
    const [p, q] = [a(u), b(u)];
    const high = Math.hypot(q.x - p.x, q.y - p.y) || 1;
    return {
      x: (p.x + q.x) / 2,
      y: (p.y + q.y) / 2,
      nx: (q.x - p.x) / high,
      ny: (q.y - p.y) / high,
      high,
    };
  };
  const [head, tail] = [middle(0), middle(1)];
  const columns = Math.round(Math.hypot(tail.x - head.x, tail.y - head.y) / (size * deep));
  const out: string[] = [];
  for (let c = 0; c < columns; c++) {
    const from = middle(c / columns);
    const to = middle((c + 1) / columns);
    const most = Math.ceil(from.high / size);
    for (let r = -most; r <= most; r++) {
      const v = (r + (c % 2) / 2) * size;
      if (Math.abs(v) + 0.4 * size > Math.min(from.high, to.high) / 2) continue;
      const [t, u] = [v - size / 2, v + size / 2];
      out.push(
        `${at(from.x + t * from.nx, from.y + t * from.ny)}* ${at(to.x + v * to.nx, to.y + v * to.ny)} ${at(from.x + u * from.nx, from.y + u * from.ny)}*`,
      );
    }
  }
  return out.join("|");
}

/**
 * Rhombic scales in slanted rows between two curves. Each row is one long line that ends `slant`
 * rows further on, and short edges split the room to the next row into `cells` scales.
 */
export function bands(
  top: string,
  bottom: string,
  rows: number,
  slant: number,
  cells: number,
): string {
  const [a, b] = [sampleCurve(top), sampleCurve(bottom)];
  const on = (row: number, v: number) => {
    // The rows bow out to the tail, as the skin over a rib does.
    const u = (row + v * slant + 1.1 * Math.sin(Math.PI * v)) / (rows + slant);
    const [p, q] = [a(u), b(u)];
    return at(p.x + v * (q.x - p.x), p.y + v * (q.y - p.y));
  };
  const out: string[] = [];
  for (let r = 0; r <= rows; r++)
    out.push(`${on(r, 0)}* ${on(r, 0.33)} ${on(r, 0.67)} ${on(r, 1)}*`);
  for (let r = 0; r < rows; r++)
    for (let c = 1; c < cells; c++) {
      const v = (c + (r % 2 ? 0.25 : -0.25)) / cells;
      out.push(`${on(r, v)}* ${on(r + 1, v - 0.12 / cells)}*`);
    }
  return out.join("|");
}

// The lengths of hairs next to each other, so that a coat does not look like a comb.
const HAIR = [1, 0.72, 0.9, 0.6, 0.82];

/**
 * Hairs along a curve. `lean` is the angle (degrees) between the curve and each hair: a small
 * one lies flat, a plus points to the right of the way that the curve runs.
 */
export function hairs(src: string, count: number, length: number, lean: number, bow = 0.1): string {
  const curve = sampleCurve(src);
  const angle = (lean * Math.PI) / 180;
  return Array.from({ length: count }, (_, i) => {
    const { x, y, dx, dy } = curve(share(i, count));
    const reach = length * HAIR[i % HAIR.length]!;
    const ex = x + reach * (dx * Math.cos(angle) - dy * Math.sin(angle));
    const ey = y + reach * (dy * Math.cos(angle) + dx * Math.sin(angle));
    return stroke(x, y, ex, ey, lean > 0 ? bow : -bow);
  }).join("|");
}

/** Hairs that lie back along a body, in even rows between two curves that run from head to tail. */
export function coat(top: string, bottom: string, gap: number, length: number, lean = 0.3): string {
  const [a, b] = [sampleCurve(top), sampleCurve(bottom)];
  let span = 0;
  for (let i = 1; i <= 24; i++)
    span += Math.hypot(a(i / 24).x - a((i - 1) / 24).x, a(i / 24).y - a((i - 1) / 24).y);
  const across = Math.max(1, Math.round(span / (length * 1.75)));
  const out: string[] = [];
  for (let row = 1, drew = true; drew; row++) {
    drew = false;
    for (let i = 0; i < across; i++) {
      const u = (i + (row % 2) * 0.5 + 0.2) / across;
      const [p, q] = [a(u), b(u)];
      const deep = Math.hypot(q.x - p.x, q.y - p.y);
      if (row * gap > deep - gap * 0.6 || u > 1) continue;
      drew = true;
      const v = (row * gap) / deep;
      const [x, y] = [p.x + v * (q.x - p.x), p.y + v * (q.y - p.y)];
      const [dx, dy] = [p.dx + v * (q.dx - p.dx), p.dy + v * (q.dy - p.dy)];
      const run = Math.hypot(dx, dy) || 1;
      // The golden ratio spreads the lengths, so no two hairs that touch are the same.
      const long = length * (0.75 + 0.5 * ((row * 0.618 + i * 0.382) % 1));
      const step = (k: number, down: number) =>
        at(
          x + long * ((k * dx) / run + (down * (q.x - p.x)) / deep),
          y + long * ((k * dy) / run + (down * (q.y - p.y)) / deep),
        );
      out.push(`${at(x, y)}* ${step(0.55, lean * 0.3)} ${step(1, lean)}*`);
    }
  }
  return out.join("|");
}
