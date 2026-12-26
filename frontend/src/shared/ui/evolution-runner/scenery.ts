/** The world round the runner: the ground, the sea it comes out of, and what grows and drifts behind. */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { STAGE_LENGTH, stageAt } from "./engine.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { STAGES, type Terrain } from "./obstacles.ts";

/** Where the ground line is on the field, from the top. */
export const GROUND_Y = 148;
/** The line of the whole drawing, animals and world. Far things are fainter, never thinner. */
export const INK_WIDTH = 1.5;
// The water is a row of compass arcs that meet in crests.
const WAVE = 28;
const WAVE_STEP = WAVE / 7;

// The depth of the water along the way: open sea, a long beach, a wet swamp, then dry land.
const DEPTHS: ReadonlyArray<readonly [x: number, depth: number]> = [
  [0, 116],
  [1.35 * STAGE_LENGTH, 116],
  [2 * STAGE_LENGTH, 66],
  [2.8 * STAGE_LENGTH, 7],
  [3.85 * STAGE_LENGTH, 5],
  [4 * STAGE_LENGTH, -4],
];

export function depthAt(x: number): number {
  let [x0, d0] = DEPTHS[0]!;
  for (const [x1, d1] of DEPTHS) {
    if (x < x1) {
      const u = Math.max(0, (x - x0) / (x1 - x0));
      return d0 + (d1 - d0) * u * u * (3 - 2 * u);
    }
    [x0, d0] = [x1, d1];
  }
  return d0;
}

/** A fixed random number from 0 to 1 for a place, so the same place always looks the same. */
function chance(place: number, salt: number): number {
  const v = Math.sin(place * 127.1 + salt * 311.7) * 43758.5453;
  return v - Math.floor(v);
}

// Far things, made with a compass and a ruler as the obstacles are, on y = 0 and drawn faint.
const FAR: Record<Terrain, readonly string[]> = {
  sea: ["M0 0A30 30 0 0 1 52 0M42.6-10A24 24 0 0 1 80 0", "M0 0A40 40 0 0 1 60 0"],
  shallows: ["M0 0A90 90 0 0 1 110 0", "M0 0A62 62 0 0 1 56 0"],
  swamp: [
    "M10 0L11-64H13L16 0M12-64A17 17 0 0 0-10-56M12-64A20 20 0 0 0-6-76M12-64A20 20 0 0 1 28-78M12-64A17 17 0 0 1 34-58",
    "M6 0V-46M6-46L-2-62M6-46L14-62M10-54L8-64M22 0V-28M22-28L17-40M22-28L28-40",
  ],
  dry: ["M0 0L16-26L22-38H54L60-24L78 0M22-38L28-20M54-38L48-18", "M0 0L34-20H78L116 0M34-20L42-8"],
  forest: [
    "M14 0V-20M-10-20H38L26-44H2ZM2-44H26L14-78Z",
    "M16 0V-38M16-20L25-32M16-26L8-36M16-38A19 19 0 1 1 16.1-38",
  ],
  savanna: [
    "M28 0L31-24L14-46M31-24L48-46M-2-46A46 46 0 0 1 66-46Z",
    "M0 0A172 172 0 0 1 128 0",
  ],
};

// Small things on the ground, lower than any obstacle.
const NEAR: Record<Terrain, string> = {
  sea: "M0 0L-1-8M3.5 0L5-5",
  shallows: "M0 0A3 3 0 0 1 6 0M10 0A2 2 0 0 1 14 0",
  swamp: "M0 0L-1-6M3 0L3.4-8M6 0L8-5",
  dry: "M0 0L2-4H7L9 0M13 0L15-2.4L17 0",
  forest: "M0 0A7 7 0 0 0-6-5M1 0V-8M2 0A7 7 0 0 1 8-5",
  savanna: "M0 0L-2-5M3 0V-7M6 0L8.4-5",
};

const CLOUD = "M0 0A7 7 0 0 1 9-7A9.5 9.5 0 0 1 26-7A7 7 0 0 1 36 0Z";

const pathCache = new Map<string, Path2D>();
export function pathOf(d: string): Path2D {
  let path = pathCache.get(d);
  if (!path) pathCache.set(d, (path = new Path2D(d)));
  return path;
}

/** Draw every item of a layer that shows. Its items lie `spacing` apart and pass at `pace` of the ground. */
function eachItem(
  left: number,
  width: number,
  pace: number,
  spacing: number,
  salt: number,
  draw: (x: number, stage: number, pick: number) => void,
): void {
  const from = left * pace;
  for (let i = Math.floor((from - 140) / spacing); i * spacing < from + width; i++) {
    const x = (i + chance(i, salt) * 0.6) * spacing;
    // The part of the way on which this item is in the middle of the field.
    draw(x - from, stageAt((x - width / 2) / pace), chance(i, salt + 1));
  }
}

export type Paint = { ink: string; ground: string; accent: string; dark: boolean };

function strokeAt(ctx: CanvasRenderingContext2D, d: string, x: number, y: number): void {
  ctx.save();
  ctx.translate(x, y);
  ctx.stroke(pathOf(d));
  ctx.restore();
}

/** The sky lies between the score and the words of a finished run, and touches neither. */
function drawSky(
  ctx: CanvasRenderingContext2D,
  paint: Paint,
  left: number,
  width: number,
  frames: number,
  starry: boolean,
  surface: number,
): void {
  if (starry) {
    ctx.fillStyle = paint.ink;
    for (let i = 0; i < 9; i++) {
      const x = (((chance(i, 40) * width - frames * 0.04) % width) + width) % width;
      ctx.globalAlpha = 0.25 + 0.3 * chance(i, 41);
      ctx.beginPath();
      ctx.arc(x, 24 + chance(i, 42) * 16, 0.7 + 0.5 * chance(i, 43), 0, 7);
      ctx.fill();
    }
    ctx.globalAlpha = 0.5;
    const moon = width * 0.72 - ((frames * 0.03) % (width * 0.6));
    strokeAt(ctx, "M5-9A10 10 0 1 0 5 9A8 8 0 0 1 5-9Z", moon, 34);
  }
  // While the water is as high as the clouds, there are none.
  ctx.globalAlpha = 0.28 * Math.max(0, Math.min(1, (surface - 50) / 30));
  eachItem(left, width, 0.12, 190, 7, (x, stage, pick) => {
    if (stage > 1) strokeAt(ctx, CLOUD, x, 40 + pick * 3);
  });
}

/** Bubbles stop under the words of a finished run: beside letters they look like dots. */
const WORDS_END = 68;

function drawBubbles(
  ctx: CanvasRenderingContext2D,
  left: number,
  width: number,
  frames: number,
  ground: (x: number) => number,
  surface: number,
): void {
  ctx.globalAlpha = 0.3;
  eachItem(left, width, 0.6, 70, 11, (x, _stage, pick) => {
    const top = Math.max(surface + 6, WORDS_END);
    const rise = GROUND_Y - 4 - top;
    if (rise < 24) return;
    const y = ground(x) - 4 - ((frames * (0.3 + pick * 0.3) + pick * 900) % rise);
    if (y < top) return;
    ctx.beginPath();
    ctx.arc(x + Math.sin(frames / 20 + pick * 9) * 1.5, y, 1.2 + pick * 1.6, 0, 7);
    ctx.stroke();
  });
}

/** Draw the world for a runner at `distance`, on a field `width` wide. */
export function drawWorld(
  ctx: CanvasRenderingContext2D,
  paint: Paint,
  distance: number,
  runnerX: number,
  width: number,
  frames: number,
  starry: boolean,
): (x: number) => number {
  const left = distance - runnerX;
  const depth = depthAt(distance);
  const surface = GROUND_Y - depth;
  // The surface is level, and the field moves with the ground under the runner, so the bed
  // ahead comes up out of the water.
  const ground = (x: number) => surface + depthAt(left + x);

  ctx.strokeStyle = paint.ink;
  ctx.lineWidth = INK_WIDTH;
  drawSky(ctx, paint, left, width, frames, starry && depth < 30, surface);

  ctx.globalAlpha = 0.16;
  eachItem(left, width, 0.3, 120, 3, (x, stage, pick) => {
    const drawings = FAR[STAGES[stage]!.terrain];
    strokeAt(ctx, drawings[Math.floor(pick * drawings.length)]!, x, ground(x + 30));
  });

  if (surface < GROUND_Y + 2) {
    let last = 0;
    while (last < width && ground(last) > surface) last += 4;
    if (last > 0) {
      ctx.beginPath();
      // The points move with the waves, so that each crest stays sharp.
      const drift = left + frames * 0.34;
      const from = Math.floor(drift / WAVE_STEP);
      for (let i = from; i * WAVE_STEP - drift < last + WAVE_STEP; i++) {
        const x = i * WAVE_STEP - drift;
        const u = (((i % 7) + 7) % 7) / 7;
        const calm = Math.max(0, Math.min(1, (ground(x) - surface) / 20));
        ctx.lineTo(x, surface + calm * (13 * u * (1 - u) - 1.6));
      }
      ctx.globalAlpha = 0.42;
      ctx.stroke();
      for (let x = last; x >= 0; x -= 4) ctx.lineTo(x, ground(x));
      ctx.closePath();
      ctx.globalAlpha = 0.045;
      ctx.fillStyle = paint.ink;
      ctx.fill();
      drawBubbles(ctx, left, width, frames, ground, surface);
    }
  }

  ctx.globalAlpha = 0.34;
  eachItem(left, width, 1, 74, 5, (x, stage) =>
    strokeAt(ctx, NEAR[STAGES[stage]!.terrain], x, ground(x)),
  );
  ctx.globalAlpha = 0.3;
  ctx.beginPath();
  eachItem(left, width, 1, 23, 6, (x, _stage, pick) => {
    const y = ground(x) + 5 + pick * 13;
    ctx.moveTo(x, y);
    ctx.lineTo(x + 2 + ((pick * 37) % 7), y);
  });
  ctx.stroke();

  ctx.globalAlpha = 0.75;
  ctx.beginPath();
  for (let x = 0; x < width + 8; x += 8) ctx.lineTo(x, ground(x));
  ctx.stroke();
  ctx.globalAlpha = 1;
  return ground;
}
