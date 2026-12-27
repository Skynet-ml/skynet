/**
 * Morph engine for the ten-animal evolution figure (Haikouichthys → … → Homo sapiens).
 *
 * Each animal is drawn freely (see evolution-animals.ts), so consecutive animals do not
 * share a part list. For every step the engine first pairs parts that name the same body
 * part (body, head, each limb), so limbs map one to one, then pairs every other part with
 * its nearest counterpart of the same class (outline, stroke or ink dot) by position and size,
 * keeping each detail on the body part it decorates (a finger never becomes a toe),
 * resamples both at uniform arc length, and aligns their start point and direction so
 * the outline flows from one animal into the next. A new body part (a first fin, a far
 * leg, a head) grows out of the body through the whole step. Other parts with no
 * counterpart shrink and fade (leaving early) or grow and show (arriving late). One
 * outside the animal (a sail, a tail fin, a spear) shrinks into or grows out of the
 * animal, together with the parts that touch it; one inside it uses its own centre.
 * While an animal rests, its exact authored curves are drawn.
 *
 * A caller can pass a warp that moves the points of each part before they are drawn.
 * The scene uses it to make an animal swim or walk (see evolution-scene.ts).
 */

import type { AnimalDef, PartKind, PartRole } from "./evolution-animals.ts";

export const EVOLUTION_VIEWBOX = "0 0 200 160";

export type PartFill = "ground" | "ink" | null;

/** One drawn path of a frame, in back-to-front order. */
export type FramePart = {
  d: string;
  fill: PartFill;
  opacity: number;
  /** Thin inner lines (scales, ribs, fur), lighter than the outline that they sit on. */
  fine?: boolean;
};

type Ctrl = { x: number; y: number; sharp: boolean; /** Compass radius, or 0. */ r: number };

/**
 * Parse "x y x y* x y@r …" into control points. A plain point is on a smooth curve, "*" is a
 * corner, and "@r" is a compass circle that the line wraps: straight up to it, then round it.
 * Outlines run clockwise, so a positive radius turns outward (a knee, a skull) and a negative
 * one turns inward (the front of an ankle).
 */
export function parsePoints(d: string): Ctrl[] {
  const tokens = d.trim().split(/[\s,]+/);
  const pts: Ctrl[] = [];
  for (let i = 0; i + 1 < tokens.length; i += 2) {
    const [y, radius] = tokens[i + 1]!.split("@");
    pts.push({
      x: Number(tokens[i]),
      y: Number.parseFloat(y!),
      sharp: y!.endsWith("*"),
      r: Number(radius ?? 0),
    });
  }
  return pts;
}

type Vec = [number, number];

// A handle this share of its chord draws a near-true circle through four points.
const HANDLE = 0.39;

/** The direction of the circle through a smooth point and its two neighbours. */
function smoothTangent(a: Ctrl, p: Ctrl, b: Ctrl): Vec {
  const la = Math.hypot(p.x - a.x, p.y - a.y) || 1;
  const lb = Math.hypot(b.x - p.x, b.y - p.y) || 1;
  const tx = ((p.x - a.x) / la) * lb + ((b.x - p.x) / lb) * la;
  const ty = ((p.y - a.y) / la) * lb + ((b.y - p.y) / lb) * la;
  const l = Math.hypot(tx, ty) || 1;
  return [tx / l, ty / l];
}

/** The outward normal of the straight line that touches the compass circles of `a` and `b`. */
function beltNormal(a: Ctrl, b: Ctrl): Vec {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const l = Math.hypot(dx, dy) || 1;
  const along = Math.max(-1, Math.min(1, (a.r - b.r) / l));
  const across = Math.sqrt(1 - along * along);
  return [(dx / l) * along + (dy / l) * across, (dy / l) * along - (dx / l) * across];
}

/** Append the arc round the circle of `p` from the normal `from` to the normal `to`. */
function pushArc(out: number[], p: Ctrl, from: Vec, to: Vec) {
  const start = Math.atan2(from[1], from[0]);
  const turn = 2 * Math.PI;
  let sweep = (((Math.atan2(to[1], to[0]) - start) % turn) + turn) % turn;
  if (p.r < 0) sweep -= turn;
  // Two lines that meet the circle at one point leave no arc; rounding must not make it a full loop.
  if (Math.abs(sweep) > turn - 0.02) sweep = 0;
  const count = Math.max(1, Math.ceil(Math.abs(sweep) / (Math.PI / 2)));
  const step = sweep / count;
  const h = (4 / 3) * Math.tan(step / 4);
  for (let i = 0; i < count; i++) {
    const a0 = start + step * i;
    const a1 = a0 + step;
    const [c0, s0, c1, s1] = [Math.cos(a0), Math.sin(a0), Math.cos(a1), Math.sin(a1)];
    out.push(
      p.x + p.r * (c0 - h * s0),
      p.y + p.r * (s0 + h * c0),
      p.x + p.r * (c1 + h * s1),
      p.y + p.r * (s1 - h * c1),
      p.x + p.r * c1,
      p.y + p.r * s1,
    );
  }
}

/** Turn control points into a cubic Bézier chain [x0, y0, c1x, c1y, c2x, c2y, x1, y1, …]. */
function toBezier(pts: Ctrl[], closed: boolean): Float64Array {
  const n = pts.length;
  if (n === 1) {
    const p = pts[0]!;
    const out = [p.x, p.y - p.r];
    for (const [a, b] of [
      [
        [0, -1],
        [0, 1],
      ],
      [
        [0, 1],
        [0, -1],
      ],
    ] as Array<[Vec, Vec]>)
      pushArc(out, p, a, b);
    return Float64Array.from(out);
  }
  const at = (i: number) => pts[(i + n) % n]!;
  const smooth = (i: number) => !at(i).r && !at(i).sharp && (closed || (i > 0 && i < n - 1));
  const touch = (i: number, normal: Vec): Vec => [
    at(i).x + at(i).r * normal[0],
    at(i).y + at(i).r * normal[1],
  ];
  const spans = closed ? n : n - 1;
  const first = touch(0, beltNormal(at(0), at(1)));
  const out = [...first];
  for (let s = 0; s < spans; s++) {
    const a = at(s);
    const b = at(s + 1);
    const normal = beltNormal(a, b);
    const p0 = touch(s, normal);
    const p1 = touch(s + 1, normal);
    const h = HANDLE * Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
    const t0 = smooth(s)
      ? smoothTangent(at(s - 1), a, b)
      : a.r
        ? ([-normal[1], normal[0]] as Vec)
        : null;
    const t1 = smooth(s + 1)
      ? smoothTangent(a, b, at(s + 2))
      : b.r
        ? ([-normal[1], normal[0]] as Vec)
        : null;
    // A corner takes its handle from the far side of the span, so the curve runs into it evenly.
    const c1: Vec = t0
      ? [p0[0] + t0[0] * h, p0[1] + t0[1] * h]
      : t1
        ? [p0[0] + (p1[0] - t1[0] * h - p0[0]) / 2, p0[1] + (p1[1] - t1[1] * h - p0[1]) / 2]
        : [p0[0] + (p1[0] - p0[0]) / 3, p0[1] + (p1[1] - p0[1]) / 3];
    const c2: Vec = t1
      ? [p1[0] - t1[0] * h, p1[1] - t1[1] * h]
      : t0
        ? [p1[0] + (c1[0] - p1[0]) / 2, p1[1] + (c1[1] - p1[1]) / 2]
        : [p1[0] + (p0[0] - p1[0]) / 3, p1[1] + (p0[1] - p1[1]) / 3];
    out.push(...c1, ...c2, ...p1);
    if (b.r && (closed || s + 1 < n - 1)) pushArc(out, b, normal, beltNormal(b, at(s + 2)));
  }
  return Float64Array.from(out);
}

const r = (v: number) => Math.round(v * 10) / 10;

/** Serialise one Bézier chain as an SVG path. */
function chainToPath(c: Float64Array, closed: boolean): string {
  let d = `M${r(c[0]!)} ${r(c[1]!)}`;
  for (let k = 2; k < c.length; k += 6) {
    d += `C${r(c[k]!)} ${r(c[k + 1]!)} ${r(c[k + 2]!)} ${r(c[k + 3]!)} ${r(c[k + 4]!)} ${r(c[k + 5]!)}`;
  }
  return closed ? `${d}Z` : d;
}

/** Serialise sampled points as a polyline path. */
function pointsToPath(p: Float64Array, closed: boolean): string {
  let d = `M${r(p[0]!)} ${r(p[1]!)}`;
  for (let k = 2; k < p.length; k += 2) d += `L${r(p[k]!)} ${r(p[k + 1]!)}`;
  return closed ? `${d}Z` : d;
}

/** The first `t` (0 → 1) of one cubic span; the span starts at the point before index `i`. */
function spanToPath(c: Float64Array, i: number, t: number): string {
  let out = "C";
  const [x0, y0] = [c[i - 2]!, c[i - 1]!];
  const u = 1 - t;
  const ax = u * x0 + t * c[i]!;
  const ay = u * y0 + t * c[i + 1]!;
  const bx = u * c[i]! + t * c[i + 2]!;
  const by = u * c[i + 1]! + t * c[i + 3]!;
  const abx = u * ax + t * bx;
  const aby = u * ay + t * by;
  const bcx = u * bx + t * (u * c[i + 2]! + t * c[i + 4]!);
  const bcy = u * by + t * (u * c[i + 3]! + t * c[i + 5]!);
  out += `${r(ax)} ${r(ay)} ${r(abx)} ${r(aby)} ${r(u * abx + t * bcx)} ${r(u * aby + t * bcy)}`;
  return out;
}

/**
 * The strokes of a detail as one path with `k` (0 → 1) of it drawn. The strokes grow together,
 * but each one starts a little after the one before it, so the lines run over the animal.
 */
function strokesToPath(c: Float64Array, starts: number[], k: number): string {
  let d = "";
  const last = Math.max(1, starts.length - 1);
  starts.forEach((start, j) => {
    const spans = ((starts[j + 1] ?? c.length) - start - 2) / 6;
    let left = Math.min(1, 2 * k - j / last) * spans;
    if (left <= 0) return;
    d += `M${r(c[start]!)} ${r(c[start + 1]!)}`;
    for (let i = start + 2; left > 0; i += 6, left--) d += spanToPath(c, i, Math.min(1, left));
  });
  return d;
}

type PartClass = "outline" | "stroke" | "dot" | "detail";

const CLASS_OF: Record<PartKind, PartClass> = {
  solid: "outline",
  limb: "outline",
  line: "stroke",
  ring: "stroke",
  dot: "dot",
  detail: "detail",
};

const FILL_OF: Record<PartKind, PartFill> = {
  solid: "ground",
  limb: "ground",
  dot: "ink",
  line: null,
  ring: null,
  detail: null,
};

// Samples per part while morphing: enough that a 100 ms flow reads as a smooth curve.
// A detail has none: its own points ride the outline that holds it (see `ridersOf`).
const SAMPLES: Record<PartClass, number> = { outline: 96, stroke: 16, dot: 12, detail: 0 };

export type Part = {
  kind: PartKind;
  role: PartRole | null;
  /** The named part this one sits on: its own role, or for a detail, the nearest named outline's. */
  host: PartRole | null;
  cls: PartClass;
  closed: boolean;
  fill: PartFill;
  /** Exact authored path, drawn while the animal rests. */
  d: string;
  /** The authored curve as a Bézier chain, for a rest that a warp moves. */
  bez: Float64Array;
  /** Where each stroke of a detail starts in `bez`. Every other part is one stroke. */
  starts: number[];
  /** The outline that a detail is drawn on: the index of the last one before it. */
  on: number;
  /** Dense polyline along the curve (x, y pairs) with cumulative length, for resampling. */
  dense: Float64Array;
  cum: Float64Array;
  cx: number;
  cy: number;
  /** Where a limb turns: its first compass circle, or the middle between its two ends. */
  joint: { x: number; y: number };
  length: number;
  /** Centre and length relative to the whole animal (its box scaled to 100), used for pairing. */
  nx: number;
  ny: number;
  nlength: number;
};

export type Animal = {
  key: string;
  name: string;
  parts: Part[];
};

const DENSE_STEPS = 10;

function densify(bez: Float64Array): { dense: Float64Array; cum: Float64Array } {
  const spans = (bez.length - 2) / 6;
  const n = spans * DENSE_STEPS + 1;
  const dense = new Float64Array(n * 2);
  dense[0] = bez[0]!;
  dense[1] = bez[1]!;
  let w = 2;
  for (let s = 0; s < spans; s++) {
    const k = s * 6;
    const [x0, y0, x1, y1, x2, y2, x3, y3] = [
      bez[k]!,
      bez[k + 1]!,
      bez[k + 2]!,
      bez[k + 3]!,
      bez[k + 4]!,
      bez[k + 5]!,
      bez[k + 6]!,
      bez[k + 7]!,
    ];
    for (let j = 1; j <= DENSE_STEPS; j++) {
      const t = j / DENSE_STEPS;
      const u = 1 - t;
      dense[w++] = u * u * u * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3;
      dense[w++] = u * u * u * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3;
    }
  }

  const cum = new Float64Array(n);
  for (let i = 1; i < n; i++) {
    cum[i] =
      cum[i - 1]! +
      Math.hypot(dense[2 * i]! - dense[2 * i - 2]!, dense[2 * i + 1]! - dense[2 * i - 1]!);
  }
  return { dense, cum };
}

/** A reader of the open curve through `src`: the point and direction at `t` (0 → 1) of its length. */
export function sampleCurve(src: string) {
  const { dense, cum } = densify(toBezier(parsePoints(src), false));
  const last = cum.length - 1;
  return (t: number) => {
    const goal = Math.min(1, Math.max(0, t)) * cum[last]!;
    let i = 1;
    while (i < last && cum[i]! < goal) i++;
    const [x0, y0, x1, y1] = [
      dense[2 * i - 2]!,
      dense[2 * i - 1]!,
      dense[2 * i]!,
      dense[2 * i + 1]!,
    ];
    const span = cum[i]! - cum[i - 1]! || 1;
    const k = (goal - cum[i - 1]!) / span;
    return {
      x: x0 + k * (x1 - x0),
      y: y0 + k * (y1 - y0),
      dx: (x1 - x0) / span,
      dy: (y1 - y0) / span,
    };
  };
}

function buildPart(kind: PartKind, src: string, role: PartRole | null): Part {
  const closed = kind === "solid" || kind === "ring" || kind === "dot";
  const strokes = src.split("|").map(parsePoints);
  const [head, end] = [strokes[0]![0]!, strokes.at(-1)!.at(-1)!];
  const chains = strokes.map((points) => toBezier(points, closed));
  const starts: number[] = [];
  let size = 0;
  for (const chain of chains) {
    starts.push(size);
    size += chain.length;
  }
  const bez = new Float64Array(size);
  chains.forEach((chain, i) => bez.set(chain, starts[i]!));
  const { dense, cum } = densify(chains[0]!);
  const n = cum.length;
  let cx = 0;
  let cy = 0;
  for (let i = 0; i < n; i++) {
    cx += dense[2 * i]!;
    cy += dense[2 * i + 1]!;
  }
  return {
    kind,
    role,
    host: role,
    cls: CLASS_OF[kind],
    closed,
    fill: FILL_OF[kind],
    d: kind === "detail" ? strokesToPath(bez, starts, 1) : chainToPath(bez, closed),
    bez,
    starts,
    on: -1,
    dense,
    cum,
    cx: cx / n,
    cy: cy / n,
    joint: head.r ? { x: head.x, y: head.y } : { x: (head.x + end.x) / 2, y: (head.y + end.y) / 2 },
    length: cum[n - 1]!,
    nx: 0,
    ny: 0,
    nlength: 0,
  };
}

// How far outside a named part a detail can sit and still belong to it.
const HOST_REACH = 10;

function buildAnimal({ key, name, parts }: AnimalDef): Animal {
  const built = parts.map(([kind, src, role]) => buildPart(kind, src, role ?? null));
  let outline = -1;
  built.forEach((p, i) => {
    if (p.cls === "outline") outline = i;
    if (p.cls !== "detail") return;
    p.on = outline;
    p.host = built[outline]!.role;
  });
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  for (const p of built) {
    if (p.cls === "detail") continue;
    for (let i = 0; i < p.dense.length; i += 2) {
      x0 = Math.min(x0, p.dense[i]!);
      x1 = Math.max(x1, p.dense[i]!);
      y0 = Math.min(y0, p.dense[i + 1]!);
      y1 = Math.max(y1, p.dense[i + 1]!);
    }
  }
  // Pair parts by where they sit on the animal, not on the page: a shrew's body should
  // still find an ape's body even though the ape is drawn several times larger.
  const scale = 100 / Math.max(x1 - x0, y1 - y0, 1);
  for (const p of built) {
    p.nx = (p.cx - (x0 + x1) / 2) * scale;
    p.ny = (p.cy - (y0 + y1) / 2) * scale;
    p.nlength = p.length * scale;
  }
  const named = built.filter((p) => p.role);
  for (const p of built) {
    if (p.host || p.cls === "outline" || p.cls === "detail") continue;
    let best = Infinity;
    let nearest: Part | null = null;
    // A detail that fits whole inside a part is drawn on it (a belt on the body, not on the thigh).
    const holds = (o: Part) =>
      p.dense.every((_, k) => k % 2 || isInside(o.dense, p.dense[k]!, p.dense[k + 1]!));
    const whole = named.filter(holds);
    for (const o of whole.length ? whole : named) {
      const d = nearestPoint(o.dense, p.cx, p.cy)[2];
      if (d < best) {
        best = d;
        nearest = o;
      }
    }
    // A detail far outside every named part (a sail ray, a spear tip) belongs to none of them.
    if (nearest && (best <= HOST_REACH || isInside(nearest.dense, p.cx, p.cy)))
      p.host = nearest.role;
  }
  return { key, name, parts: built };
}

/**
 * `count` points at uniform arc length. A loop leaves out its closing duplicate (the
 * path closes with Z); an open walk includes both ends, so a closed outline walked
 * open still draws its full loop.
 */
function resample(part: Part, count: number, loop: boolean): Float64Array {
  const { dense, cum, length } = part;
  const out = new Float64Array(count * 2);
  const steps = loop ? count : count - 1;
  let j = 0;
  for (let i = 0; i < count; i++) {
    const s = (length * i) / steps;
    while (j < cum.length - 2 && cum[j + 1]! < s) j++;
    const span = cum[j + 1]! - cum[j]! || 1;
    const t = Math.min(1, Math.max(0, (s - cum[j]!) / span));
    out[2 * i] = dense[2 * j]! + (dense[2 * j + 2]! - dense[2 * j]!) * t;
    out[2 * i + 1] = dense[2 * j + 1]! + (dense[2 * j + 3]! - dense[2 * j + 1]!) * t;
  }
  return out;
}

/** Reorder `b` (rotation for loops, direction for both) to sit closest to `a`, comparing shapes about their centres. */
function align(
  a: Float64Array,
  b: Float64Array,
  loop: boolean,
  ac: [number, number],
  bc: [number, number],
): Float64Array {
  const n = a.length / 2;
  const m = b.length / 2;
  const place = (i: number, shift: number, rev: boolean) => ((rev ? 2 * m - 1 - i : i) + shift) % m;
  let best = Infinity;
  let bestShift = 0;
  let bestRev = false;
  for (const rev of [false, true]) {
    for (let shift = 0; shift < (loop ? m : 1); shift++) {
      let cost = 0;
      for (let i = 0; i < n && cost < best; i++) {
        const k = place(i, shift, rev);
        const dx = a[2 * i]! - ac[0] - (b[2 * k]! - bc[0]);
        const dy = a[2 * i + 1]! - ac[1] - (b[2 * k + 1]! - bc[1]);
        cost += dx * dx + dy * dy;
      }
      if (cost < best) {
        best = cost;
        bestShift = shift;
        bestRev = rev;
      }
    }
  }
  const out = new Float64Array(a.length);
  for (let i = 0; i < n; i++) {
    const k = place(i, bestShift, bestRev);
    out[2 * i] = b[2 * k]!;
    out[2 * i + 1] = b[2 * k + 1]!;
  }
  return out;
}

type Pair = { a: number; b: number; from: Float64Array; to: Float64Array; closed: boolean };

/**
 * A point (x, y) on the outline of the named part `part`; `lead` marks the longest part of its
 * group. A `slow` group (a sail, a tail, a spear) is long, so it takes the whole morph to grow or shrink.
 */
type Anchor = { part: number; x: number; y: number; lead: boolean; slow: boolean };

/** A new body part of the next animal: it grows out of the point (ax, ay) of the body outline. */
type Bud = { b: number; ax: number; ay: number; to: Float64Array; closed: boolean; order: number };

/** What an unpaired part follows in a morph: the point at index `at` of the sampled outline `pair`, or a new body part. */
type Ride = { pair: Pair; at: number } | { bud: Bud };

export type Transition = {
  from: Animal;
  to: Animal;
  pairs: Pair[];
  /** The body of `from` that the buds grow out of, or -1. */
  body: number;
  buds: Bud[];
  leaving: number[];
  arriving: number[];
  /** Sampled shapes for unpaired parts, keyed `a<index>` (leaving) or `b<index>` (arriving). */
  lone: Map<string, Float64Array>;
  /** Where an unpaired part outside its animal shrinks to or grows from, with the keys of `lone`. */
  anchors: Map<string, Anchor>;
  /** The outline point that an unpaired part rides in this morph, with the keys of `lone`. */
  rides: Map<string, Ride>;
  /** The details on each outline, with the keys of `lone` (here for paired outlines too). */
  riders: Map<string, Rider[]>;
};

/**
 * A detail in a morph. `weights` ties each of its points to all the points of the outline that
 * holds it, so the scales and ribs flow with the skin while one animal becomes the next.
 */
type Rider = { index: number; part: Part; weights: Float32Array };

/** Mean value coordinates of (x, y) in the polygon `cage`, written to `out` from `at`. */
function tie(cage: Float64Array, x: number, y: number, out: Float32Array, at: number) {
  const n = cage.length / 2;
  let sum = 0;
  let ax = cage[2 * n - 2]! - x;
  let ay = cage[2 * n - 1]! - y;
  let bx = cage[0]! - x;
  let by = cage[1]! - y;
  const tangent = (px: number, py: number, qx: number, qy: number) => {
    const cross = px * qy - py * qx;
    const span = Math.hypot(px, py) * Math.hypot(qx, qy) - px * qx - py * qy;
    return span / (Math.abs(cross) < 1e-6 ? 1e-6 : cross);
  };
  let before = tangent(ax, ay, bx, by);
  for (let i = 0; i < n; i++) {
    const k = 2 * ((i + 1) % n);
    [ax, ay, bx, by] = [bx, by, cage[k]! - x, cage[k + 1]! - y];
    const after = tangent(ax, ay, bx, by);
    const w = (before + after) / Math.max(1e-4, Math.hypot(ax, ay));
    out[at + i] = w;
    sum += w;
    before = after;
  }
  for (let i = 0; i < n; i++) out[at + i]! /= sum;
}

function ridersOf(animal: Animal, outline: number, cage: Float64Array): Rider[] {
  return animal.parts.flatMap((part, index) => {
    if (part.on !== outline || part.cls !== "detail") return [];
    const n = cage.length / 2;
    const weights = new Float32Array((part.bez.length / 2) * n);
    for (let i = 0; i < part.bez.length / 2; i++)
      tie(cage, part.bez[2 * i]!, part.bez[2 * i + 1]!, weights, i * n);
    return [{ index, part, weights }];
  });
}

/**
 * The detail, `k` (0 → 1) of it drawn, on an outline that the morph moved by `moved`. It keeps the
 * walk of its own animal under that, so it does not jump where the morph starts or ends.
 */
function ridden(
  { part, weights }: Rider,
  moved: Float64Array,
  k: number,
  warp: Warp | undefined,
): FramePart {
  const n = moved.length / 2;
  const xy = part.bez.slice();
  warp?.(part, xy);
  for (let i = 0; i < xy.length / 2; i++) {
    for (let j = 0; j < n; j++) {
      const w = weights[i * n + j]!;
      xy[2 * i]! += w * moved[2 * j]!;
      xy[2 * i + 1]! += w * moved[2 * j + 1]!;
    }
  }
  return { d: strokesToPath(xy, part.starts, k), fill: null, opacity: 1, fine: true };
}

// How far apart (on the 100-unit animal scale) and how different in length two parts may be and still pair.
const PAIR_DISTANCE = 22;
const LENGTH_WEIGHT = 0.6;
// Outlines carry the silhouette, so they pair loosely (a shrew's stubby leg still becomes an
// ape's long one); detail strokes pair strictly, or else fade, rather than fly across the body.
const MAX_PAIR_COST: Record<PartClass, number> = { outline: 4, stroke: 2.2, dot: 5, detail: 0 };

// A stroke longer than this does not pair with one that points more than MAX_TURN away:
// the turn would sweep it across the figure, so the two fade instead.
const TURN_MIN_LENGTH = 10;
const MAX_TURN = Math.PI / 3;

// A big part does not pair with a much smaller one: a sail would shrink into a hand, and take
// one of its rays along as a belt.
const MAX_OUTLINE_RATIO = 4;
const LONG_STROKE = 30;
const MAX_LONG_STROKE_RATIO = 2;

/** The angle between the lines through the two ends of each open stroke (0 to 90 degrees). */
function turnBetween(a: Part, b: Part): number {
  const angle = (p: Part) => {
    const n = p.dense.length;
    return Math.atan2(p.dense[n - 1]! - p.dense[1]!, p.dense[n - 2]! - p.dense[0]!);
  };
  const d = Math.abs(angle(a) - angle(b)) % Math.PI;
  return Math.min(d, Math.PI - d);
}

function pairCost(a: Part, b: Part): number {
  // Named parts only ever become the same part of the next animal (see buildTransition).
  if (a.cls !== b.cls || a.role || b.role) return Infinity;
  if (a.host !== b.host) return Infinity;
  const apart = Math.hypot(a.nx - b.nx, a.ny - b.ny);
  // An outline with no name (a fin, a sail) pairs only with one at the same place on the animal.
  if (a.cls === "outline" && apart > PAIR_DISTANCE) return Infinity;
  const longer = Math.max(a.length, b.length);
  const ratio = longer / Math.min(a.length, b.length);
  if (a.cls === "outline" && ratio > MAX_OUTLINE_RATIO) return Infinity;
  if (a.cls === "stroke" && longer > LONG_STROKE && ratio > MAX_LONG_STROKE_RATIO) return Infinity;
  // A mouth line that becomes an eye ring is a half ring on the way, and that reads as a smile.
  if (a.cls === "stroke" && a.closed !== b.closed) return Infinity;
  if (
    a.cls === "stroke" &&
    !a.closed &&
    !b.closed &&
    Math.min(a.length, b.length) > TURN_MIN_LENGTH &&
    turnBetween(a, b) > MAX_TURN
  ) {
    return Infinity;
  }
  return (
    apart / PAIR_DISTANCE + LENGTH_WEIGHT * Math.abs(Math.log((a.nlength + 1) / (b.nlength + 1)))
  );
}

/** The point of a polyline (x, y pairs) that is nearest to (x, y), and its distance. */
function nearestPoint(dense: Float64Array, x: number, y: number): [number, number, number] {
  let best: [number, number, number] = [x, y, Infinity];
  for (let i = 0; i + 3 < dense.length; i += 2) {
    const ax = dense[i]!;
    const ay = dense[i + 1]!;
    const dx = dense[i + 2]! - ax;
    const dy = dense[i + 3]! - ay;
    const k = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1)));
    const d = Math.hypot(ax + dx * k - x, ay + dy * k - y);
    if (d < best[2]) best = [ax + dx * k, ay + dy * k, d];
  }
  return best;
}

/** Whether (x, y) is inside the closed outline (x, y pairs), by the even-odd rule. */
function isInside(dense: Float64Array, x: number, y: number): boolean {
  let inside = false;
  for (let i = 0, j = dense.length - 2; i < dense.length; j = i, i += 2) {
    const yi = dense[i + 1]!;
    const yj = dense[j + 1]!;
    if (yi > y !== yj > y && x < dense[i]! + ((y - yi) * (dense[j]! - dense[i]!)) / (yj - yi))
      inside = !inside;
  }
  return inside;
}

// Unpaired parts this near to each other leave or arrive as one group.
const TOUCH = 3;
// A group with a lead longer than this grows or shrinks over the whole morph. In the short
// fade span a sail rises in about 40 ms, and that reads as a pop.
const SLOW_LENGTH = 15;

/** Whether two parts touch, or one has its centre inside the other. */
function touches(a: Part, b: Part, sa: Float64Array, sb: Float64Array): boolean {
  if ((b.closed && isInside(b.dense, a.cx, a.cy)) || (a.closed && isInside(a.dense, b.cx, b.cy)))
    return true;
  for (let i = 0; i < sa.length; i += 2)
    if (nearestPoint(b.dense, sa[i]!, sa[i + 1]!)[2] <= TOUCH) return true;
  for (let i = 0; i < sb.length; i += 2)
    if (nearestPoint(a.dense, sb[i]!, sb[i + 1]!)[2] <= TOUCH) return true;
  return false;
}

/**
 * The anchors of the unpaired parts `lone` of an animal. A part outside every named outline
 * gets the nearest point of a named outline. Parts that touch (a sail and its rays, a spear
 * and its tip) share the anchor of the longest one, so the group keeps its shape.
 */
function anchorsOf(
  animal: Animal,
  lone: number[],
  shape: (i: number) => Float64Array,
): Map<number, Anchor> {
  const parts = animal.parts;
  const named = parts.flatMap((p, i) => (p.role && p.cls === "outline" ? [i] : []));
  const outside = lone.filter(
    (i) => !named.some((n) => isInside(parts[n]!.dense, parts[i]!.cx, parts[i]!.cy)),
  );
  const leader = new Map(outside.map((i) => [i, i]));
  const find = (i: number): number => (leader.get(i) === i ? i : find(leader.get(i)!));
  outside.forEach((i, at) => {
    for (const j of outside.slice(at + 1)) {
      const [a, b] = [find(i), find(j)];
      if (a === b || !touches(parts[i]!, parts[j]!, shape(i), shape(j))) continue;
      // The longest part leads its group.
      if (parts[a]!.length >= parts[b]!.length) leader.set(b, a);
      else leader.set(a, b);
    }
  });
  const anchors = new Map<number, Anchor>();
  for (const i of outside) {
    const lead = parts[find(i)]!;
    let best: Anchor | null = null;
    let reach = Infinity;
    // A line grows from where it comes nearest: a spear from the hand, a tail from its root.
    const from = lead.cls === "stroke" ? lead.dense : [lead.cx, lead.cy];
    for (const n of named) {
      for (let k = 0; k < from.length; k += 2) {
        const [x, y, d] = nearestPoint(parts[n]!.dense, from[k]!, from[k + 1]!);
        if (d >= reach) continue;
        reach = d;
        best = { part: n, x, y, lead: find(i) === i, slow: lead.length > SLOW_LENGTH };
      }
    }
    if (best) anchors.set(i, best);
  }
  return anchors;
}

/**
 * The outline point that the unpaired part `i` of `animal` rides in the morph, so an eye stays
 * in its moving head and a sail stays on the moving back. `side` says which end of each pair
 * `animal` is.
 */
function rideOf(
  animal: Animal,
  side: "a" | "b",
  pairs: Pair[],
  buds: Bud[],
  i: number,
  anchor: Anchor | undefined,
): Ride | null {
  const p = animal.parts[i]!;
  // An unnamed outline has no host: it follows the front-most named outline that holds its centre (hair on a head).
  const holder = [...animal.parts]
    .reverse()
    .find((o) => o.role && o.cls === "outline" && isInside(o.dense, p.cx, p.cy));
  const role = anchor ? animal.parts[anchor.part]!.role : (p.host ?? holder?.role ?? null);
  const pair = role ? pairs.find((q) => animal.parts[q[side]]!.role === role) : undefined;
  if (!pair) {
    // A new head has no outline to ride: its eye and mouth grow out of the body with it.
    const bud =
      side === "b" && role ? buds.find((q) => animal.parts[q.b]!.role === role) : undefined;
    return bud ? { bud } : null;
  }
  const own = side === "a" ? pair.from : pair.to;
  const [x, y] = anchor ? [anchor.x, anchor.y] : [p.cx, p.cy];
  let at = 0;
  for (let k = 2; k < own.length; k += 2) {
    if (Math.hypot(own[k]! - x, own[k + 1]! - y) < Math.hypot(own[at]! - x, own[at + 1]! - y))
      at = k;
  }
  return { pair, at };
}

function buildTransition(from: Animal, to: Animal): Transition {
  const candidates: Array<{ a: number; b: number; cost: number }> = [];
  from.parts.forEach((pa, a) => {
    const b = pa.role ? to.parts.findIndex((pb) => pb.role === pa.role) : -1;
    if (b >= 0) candidates.push({ a, b, cost: -1 });
  });
  from.parts.forEach((pa, a) =>
    to.parts.forEach((pb, b) => {
      const cost = pairCost(pa, pb);
      if (cost < MAX_PAIR_COST[pa.cls]) candidates.push({ a, b, cost });
    }),
  );
  candidates.sort((x, y) => x.cost - y.cost);
  const usedA = new Set<number>();
  const usedB = new Set<number>();
  const pairs: Pair[] = [];
  for (const { a, b } of candidates) {
    if (usedA.has(a) || usedB.has(b)) continue;
    usedA.add(a);
    usedB.add(b);
    const pa = from.parts[a]!;
    const pb = to.parts[b]!;
    const loop = pa.closed && pb.closed;
    const count = SAMPLES[pa.cls];
    // A loop with an open partner opens where it fits that partner best: the last sample is the first one again.
    const free = (p: Part) => resample(p, p.closed && !loop ? count - 1 : count, p.closed);
    const ends: [[number, number], [number, number]] = [
      [pa.cx, pa.cy],
      [pb.cx, pb.cy],
    ];
    const opens = pa.closed && !loop;
    const sa = opens ? align(free(pb), free(pa), true, ends[1], ends[0]) : free(pa);
    const sb = opens ? free(pb) : align(sa, free(pb), pb.closed, ends[0], ends[1]);
    pairs.push({ a, b, from: sa, to: sb, closed: loop });
  }
  // A named outline with no counterpart starts at the point of the body that is nearest to it.
  const body = from.parts.findIndex((p) => p.role === "body");
  const toBody = to.parts.findIndex((p) => p.role === "body");
  const buds: Bud[] = [];
  to.parts.forEach((pb, b) => {
    if (body < 0 || usedB.has(b) || !pb.role || pb.cls !== "outline") return;
    usedB.add(b);
    const [ax, ay] = nearestPoint(from.parts[body]!.dense, pb.cx, pb.cy);
    // Until the parts take the order of the next animal, a far limb stays behind the body.
    const order = body + (b < toBody ? -0.5 : 0.5);
    buds.push({
      b,
      ax,
      ay,
      to: resample(pb, SAMPLES.outline, pb.closed),
      closed: pb.closed,
      order,
    });
  });
  const lone = new Map<string, Float64Array>();
  const alone = (parts: Part[], used: Set<number>) =>
    parts.map((_, i) => i).filter((i) => !used.has(i) && parts[i]!.cls !== "detail");
  const leaving = alone(from.parts, usedA);
  const arriving = alone(to.parts, usedB);
  for (const i of leaving)
    lone.set(`a${i}`, resample(from.parts[i]!, SAMPLES[from.parts[i]!.cls], from.parts[i]!.closed));
  for (const i of arriving)
    lone.set(`b${i}`, resample(to.parts[i]!, SAMPLES[to.parts[i]!.cls], to.parts[i]!.closed));
  const anchors = new Map<string, Anchor>();
  for (const [i, anchor] of anchorsOf(from, leaving, (k) => lone.get(`a${k}`)!))
    anchors.set(`a${i}`, anchor);
  for (const [i, anchor] of anchorsOf(to, arriving, (k) => lone.get(`b${k}`)!))
    anchors.set(`b${i}`, anchor);
  const rides = new Map<string, Ride>();
  for (const i of leaving) {
    const ride = rideOf(from, "a", pairs, buds, i, anchors.get(`a${i}`));
    if (ride) rides.set(`a${i}`, ride);
  }
  for (const i of arriving) {
    const ride = rideOf(to, "b", pairs, buds, i, anchors.get(`b${i}`));
    if (ride) rides.set(`b${i}`, ride);
  }
  const riders = new Map<string, Rider[]>();
  for (const { a, b, from: sa, to: sb } of pairs) {
    riders.set(`a${a}`, ridersOf(from, a, sa));
    riders.set(`b${b}`, ridersOf(to, b, sb));
  }
  for (const bud of buds) riders.set(`b${bud.b}`, ridersOf(to, bud.b, bud.to));
  for (const i of leaving) riders.set(`a${i}`, ridersOf(from, i, lone.get(`a${i}`)!));
  for (const i of arriving) riders.set(`b${i}`, ridersOf(to, i, lone.get(`b${i}`)!));
  return { from, to, pairs, body, buds, leaving, arriving, lone, anchors, rides, riders };
}

/** Moves the points of one part in place (x, y pairs). */
export type Warp = (part: Part, xy: Float64Array) => void;

function grownDetail(p: Part, k: number, warp: Warp | undefined): FramePart {
  const d = !warp && k === 1 ? p.d : strokesToPath(warped(p, p.bez, warp), p.starts, k);
  return { d, fill: null, opacity: 1, fine: true };
}

function restPart(p: Part, inner: number, warp: Warp | undefined): FramePart {
  if (p.cls === "detail") return grownDetail(p, inner, warp);
  const d = warp ? chainToPath(warped(p, p.bez, warp), p.closed) : p.d;
  return { d, fill: p.fill, opacity: 1 };
}

/**
 * The animal as authored, for the rests between morphs; a warp moves its curves. `inner` (0 → 1)
 * is how much of its inner lines is drawn.
 */
export function restFrame(animal: Animal, warp?: Warp, inner = 1): FramePart[] {
  return animal.parts.map((p) => restPart(p, inner, warp));
}

// The pen gives each part most of its time by length, and an even share so a short one still reads.
const EVEN_SHARE = 0.2;
// Each part takes this much more than its share, so the next one starts before it ends.
const PEN_OVERLAP = 1.7;

// The inner lines start this far through their outline, and take this much of the drawing.
const DETAIL_START = 0.9;
const DETAIL_SHARE = 0.3;

/** How much of each part the pen drew, 0 → 1, `t` of the way through the whole drawing. */
function strokesAt(animal: Animal, t: number): number[] {
  const inked = animal.parts.filter((p) => p.cls !== "detail");
  const total = inked.reduce((sum, p) => sum + p.length, 0);
  let start = 0;
  const strokes: Array<{ from: number; takes: number }> = [];
  for (const p of animal.parts) {
    const outline = p.cls === "detail" && strokes[p.on];
    if (outline) {
      strokes.push({ from: outline.from + outline.takes * DETAIL_START, takes: DETAIL_SHARE });
      continue;
    }
    const share = ((1 - EVEN_SHARE) * p.length) / total + EVEN_SHARE / inked.length;
    strokes.push({ from: start, takes: share * PEN_OVERLAP });
    start += share;
  }
  const end = Math.max(...strokes.map((s) => s.from + s.takes));
  return strokes.map((s) => Math.min(1, Math.max(0, (t * end - s.from) / s.takes)));
}

/**
 * Where the pen of `inkFrame` is. Strokes overlap, so it stays with the older stroke at first
 * and glides over to the newer one: it never jumps. It lifts (null) when only inner lines are left.
 */
export function penAt(animal: Animal, t: number, warp?: Warp): [x: number, y: number] | null {
  const strokes = strokesAt(animal, t);
  const inked = animal.parts.every((p, i) => p.cls === "detail" || strokes[i] === 1);
  if (inked || t >= 1) return null;
  let x = 0;
  let y = 0;
  strokes.forEach((drawn, i) => {
    const p = animal.parts[i]!;
    if ((drawn === 0 && i > 0) || p.cls === "detail") return;
    let k = 0;
    while (k < p.cum.length - 1 && p.cum[k]! < drawn * p.length) k++;
    const tip = warped(p, p.dense.slice(2 * k, 2 * k + 2), warp);
    const over = i === 0 ? 1 : Math.min(1, drawn * 2);
    x += (tip[0]! - x) * over;
    y += (tip[1]! - y) * over;
  });
  return [x, y];
}

/**
 * The animal while a pen draws it, `t` (0 → 1, already eased) of the way, back to front. A part
 * hides what is behind it only when its outline is complete, so the hidden lines go last.
 */
export function inkFrame(animal: Animal, t: number, warp?: Warp): FramePart[] {
  if (t >= 1) return restFrame(animal, warp);
  const strokes = strokesAt(animal, t);
  return animal.parts.map((p, i) => {
    const drawn = strokes[i]!;
    if (drawn === 1) return restPart(p, 1, warp);
    if (drawn === 0 || p.cls === "dot") return { d: "", fill: null, opacity: 1 };
    if (p.cls === "detail") return grownDetail(p, drawn, warp);
    let count = 1;
    while (count < p.cum.length - 1 && p.cum[count]! < drawn * p.length) count++;
    const xy = warped(p, p.dense.slice(0, 2 * (count + 1)), warp);
    return { d: pointsToPath(xy, false), fill: null, opacity: 1 };
  });
}

function warped(part: Part, xy: Float64Array, warp: Warp | undefined): Float64Array {
  if (!warp) return xy;
  const out = xy.slice();
  warp(part, out);
  return out;
}

// Leaving parts clear in the first 35% of a morph; arriving parts only show in the last 35%.
// The slow groups are the exception: they shrink into or grow out of the animal all the way.
const FADE_SPAN = 0.35;

/** The point an unpaired part scales about: its anchor on the animal, or its own centre. */
function pivot(
  animal: Animal,
  i: number,
  anchor: Anchor | undefined,
  warp: Warp | undefined,
): Float64Array {
  const p = animal.parts[i]!;
  if (!anchor) return warped(p, Float64Array.of(p.cx, p.cy), warp);
  return warped(animal.parts[anchor.part]!, Float64Array.of(anchor.x, anchor.y), warp);
}

/** The points scaled by `k` about (cx, cy), then moved by (dx, dy). */
function scaledAbout(
  p: Float64Array,
  cx: number,
  cy: number,
  k: number,
  dx: number,
  dy: number,
): Float64Array {
  const out = new Float64Array(p.length);
  for (let i = 0; i < p.length; i += 2) {
    out[i] = cx + (p[i]! - cx) * k + dx;
    out[i + 1] = cy + (p[i + 1]! - cy) * k + dy;
  }
  return out;
}

/**
 * The frame part of the unpaired part `i` of the `from` animal ("a") or the `to` animal ("b"),
 * at size and ink `k` (0 → 1), with the morph `t` of the way through. The parts that follow a
 * group leader (sail rays) only show above half size: smaller, their strokes run together
 * into a grey patch.
 */
function lonePoints(
  tr: Transition,
  side: "a" | "b",
  i: number,
  k: number,
  t: number,
  warpFrom: Warp | undefined,
  warpTo: Warp | undefined,
): { own: Float64Array; pts: Float64Array; opacity: number } | null {
  const [animal, warp] = side === "a" ? [tr.from, warpFrom] : [tr.to, warpTo];
  const p = animal.parts[i]!;
  const anchor = tr.anchors.get(side + i);
  // The lead of a slow group changes size only, like a new body part. Other parts also fade.
  const opacity = anchor && !anchor.lead ? 2 * k - 1 : anchor?.slow ? 1 : k;
  if (opacity <= 0) return null;
  const c = pivot(animal, i, anchor, warp);
  const own = warped(p, tr.lone.get(side + i)!, warp);
  let dx = 0;
  let dy = 0;
  const ride = tr.rides.get(side + i);
  if (ride && "bud" in ride) {
    const pts = scaledAbout(own, c[0]!, c[1]!, k, 0, 0);
    const root = warped(
      tr.from.parts[tr.body]!,
      Float64Array.of(ride.bud.ax, ride.bud.ay),
      warpFrom,
    );
    return { own, pts: scaledAbout(pts, root[0]!, root[1]!, t, 0, 0), opacity };
  }
  if (ride) {
    const { pair, at } = ride;
    const a = warped(tr.from.parts[pair.a]!, pair.from.slice(at, at + 2), warpFrom);
    const b = warped(tr.to.parts[pair.b]!, pair.to.slice(at, at + 2), warpTo);
    // The outline point is `t` of the way from a to b; the part sits at its own end of that path.
    const along = side === "a" ? t : t - 1;
    dx = (b[0]! - a[0]!) * along;
    dy = (b[1]! - a[1]!) * along;
  }
  return { own, pts: scaledAbout(own, c[0]!, c[1]!, k, dx, dy), opacity };
}

// The inner lines of an animal draw back in the first part of a morph; those of the next one
// grow on in the last part, while the outline that holds them is still on its way.
const DETAIL_GONE = 0.45;
const DETAIL_BACK = 0.8;

/**
 * The frame `t` (0 → 1, already eased) of the way through a transition, back to front.
 * Each animal keeps its own warp, so both ends move while one flows into the other.
 */
export function morphFrame(tr: Transition, t: number, warpFrom?: Warp, warpTo?: Warp): FramePart[] {
  const late = t >= 0.5;
  const keyed: Array<{ order: number; part: FramePart }> = [];
  /** The details on an outline that is at `pts` now, and at `own` without the morph: right above it. */
  const addRiders = (
    key: string,
    own: Float64Array,
    pts: Float64Array,
    order: number,
    opacity = 1,
  ) => {
    const leaves = key[0] === "a";
    const k = leaves ? 1 - t / DETAIL_GONE : (t - DETAIL_BACK) / (1 - DETAIL_BACK);
    const riders = tr.riders.get(key);
    if (k <= 0 || !riders?.length) return;
    const moved = pts.map((v, j) => v - own[j]!);
    for (const [i, rider] of riders.entries()) {
      const part = ridden(rider, moved, k, leaves ? warpFrom : warpTo);
      keyed.push({ order: order + (i + 1) / 1000, part: { ...part, opacity } });
    }
  };
  for (const pair of tr.pairs) {
    const from = warped(tr.from.parts[pair.a]!, pair.from, warpFrom);
    const to = warped(tr.to.parts[pair.b]!, pair.to, warpTo);
    const pts = new Float64Array(from.length);
    for (let k = 0; k < pts.length; k++) pts[k] = from[k]! + (to[k]! - from[k]!) * t;
    const src = late ? tr.to.parts[pair.b]! : tr.from.parts[pair.a]!;
    keyed.push({
      order: late ? pair.b : pair.a,
      part: { d: pointsToPath(pts, pair.closed), fill: src.fill, opacity: 1 },
    });
    addRiders(`a${pair.a}`, from, pts, late ? pair.b : pair.a);
    addRiders(`b${pair.b}`, to, pts, late ? pair.b : pair.a);
  }
  for (const bud of tr.buds) {
    const p = tr.to.parts[bud.b]!;
    const anchor = warped(tr.from.parts[tr.body]!, Float64Array.of(bud.ax, bud.ay), warpFrom);
    const own = warped(p, bud.to, warpTo);
    const pts = own.map((v, k) => anchor[k % 2]! + (v - anchor[k % 2]!) * t);
    const order = late ? bud.b : bud.order;
    keyed.push({ order, part: { d: pointsToPath(pts, bud.closed), fill: p.fill, opacity: 1 } });
    addRiders(`b${bud.b}`, own, pts, order);
  }
  const addLone = (side: "a" | "b", i: number, k: number, order: number) => {
    const at = k > 0 ? lonePoints(tr, side, i, k, t, warpFrom, warpTo) : null;
    if (!at) return;
    const { closed, fill } = (side === "a" ? tr.from : tr.to).parts[i]!;
    keyed.push({
      order,
      part: { d: pointsToPath(at.pts, closed), fill, opacity: at.opacity },
    });
    addRiders(side + i, at.own, at.pts, order, at.opacity);
  };
  const out = Math.min(1, t / FADE_SPAN);
  for (const i of tr.leaving) {
    addLone("a", i, tr.anchors.get(`a${i}`)?.slow ? 1 - t : 1 - out, late ? -1 : i);
  }
  const grow = Math.max(0, (t - (1 - FADE_SPAN)) / FADE_SPAN);
  for (const i of tr.arriving) {
    // Only a slow group shows this early. It grows behind the animal that it grows out of.
    const order = late ? i : i - tr.to.parts.length;
    addLone("b", i, tr.anchors.get(`b${i}`)?.slow ? t : grow, order);
  }
  return keyed.sort((x, y) => x.order - y.order).map((k) => k.part);
}

/** The highest point of what grows slowly out of the hand in a morph: the tip of the spear. */
export function growthTip(
  tr: Transition,
  t: number,
  warpFrom?: Warp,
  warpTo?: Warp,
): [x: number, y: number] | null {
  let tip: [number, number] | null = null;
  for (const i of tr.arriving) {
    if (!tr.anchors.get(`b${i}`)?.slow) continue;
    const xy = lonePoints(tr, "b", i, t, t, warpFrom, warpTo)?.pts ?? [];
    for (let k = 0; k + 1 < xy.length; k += 2) {
      if (!tip || xy[k + 1]! < tip[1]) tip = [xy[k]!, xy[k + 1]!];
    }
  }
  return tip;
}

export type Evolution = {
  animals: Animal[];
  /** `transitions[i]` morphs `animals[i]` into `animals[i + 1]`. */
  transitions: Transition[];
  /** Most paths any frame draws, so the component can keep a fixed pool of elements. */
  maxParts: number;
};

/** Prepare the chain once: parse every animal and pair the parts of each consecutive two. */
export function buildEvolution(defs: AnimalDef[]): Evolution {
  const animals = defs.map(buildAnimal);
  const transitions = animals.slice(1).map((to, i) => buildTransition(animals[i]!, to));
  const details = (animal: Animal) => animal.parts.filter((p) => p.cls === "detail").length;
  const maxParts = Math.max(
    ...animals.map((a) => a.parts.length),
    ...transitions.map(
      (tr) =>
        tr.pairs.length +
        tr.buds.length +
        tr.leaving.length +
        tr.arriving.length +
        // The details of both animals never show at the same time.
        Math.max(details(tr.from), details(tr.to)),
    ),
  );
  return { animals, transitions, maxParts };
}
