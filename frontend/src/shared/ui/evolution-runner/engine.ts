/**
 * The rules of the offline game: a side-scroller with the pace and the jump of Chrome's
 * offline game, in which the runner evolves from a fish into a human.
 *
 * No DOM and no clock: the caller steps it. Lengths are units of a field FIELD_HEIGHT high,
 * heights go up from the ground, and time is in frames of 1/60 s. The runner is at the world
 * position `distance`; everything else has a fixed place in the world, so a terrain, its
 * obstacles and the change of animal arrive together, with the ground.
 */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { STAGES, type Box, type ObstacleKind } from "./obstacles.ts";

export const FIELD_HEIGHT = 172;
export const STEP = 0.5;

const START_SPEED = 6;
const MAX_SPEED = 13;
const ACCELERATION = 0.001;
// Below this width there is less time to see an obstacle, so the run is slower.
const FULL_WIDTH = 600;
const NARROW_FACTOR = 1.2;

const GRAVITY = 0.6;
const JUMP_VELOCITY = 10;
const RELEASE_VELOCITY = 5;
const MIN_JUMP = 30;
const MAX_JUMP = 63;
const DROP_FACTOR = 3;
// In water a jump is a dart: as high as on land, but slower.
const WATER_VELOCITY = 0.85;
const WATER_GRAVITY = 0.72;

const POINTS_PER_UNIT = 0.025;
const STAGE_POINTS = 100;
export const STAGE_LENGTH = STAGE_POINTS / POINTS_PER_UNIT;

const GAP_FACTOR = 0.6;
const MAX_GAP_FACTOR = 1.5;
const MIN_GAP = 120;
const MIN_FLYER_GAP = 150;
const CLEAR_FRAMES = 180;
// The first creatures that swim or fly come when the first jumps are learned.
const FLYERS_FROM = 2400;
const FLYER_DRIFT = 0.8;

export const MORPH_FRAMES = 32;
// Around a change of animal nothing stands: the last obstacle is behind, the next is still far.
const CLEAR_BEFORE = 110;
const CLEAR_AFTER_FRAMES = 60;

const REVEAL_FRAMES = 24;
const RESTART_FRAMES = 72;
const FLASH_FRAMES = 120;
const NIGHT_EVERY = 700;
const NIGHT_FRAMES = 720;

/** The size of one animal in the game: what it can hit, standing and ducking. */
export type Body = {
  /** Height of the feet or the belly above the ground: a swimmer floats. */
  cruise: number;
  swims: boolean;
  /** Boxes about the centre of the animal and its lowest point. */
  stand: readonly Box[];
  /** The same while it ducks, above the ground itself. */
  duck: readonly Box[];
};

export type Obstacle = {
  kind: ObstacleKind;
  /** The left side, in the world. */
  x: number;
  /** Height of its base above the ground. */
  y: number;
  count: number;
  width: number;
  drift: number;
};

export type Status = "idle" | "intro" | "running" | "over";

export type Run = {
  status: Status;
  bodies: readonly Body[];
  random: () => number;
  /** The width of the field, and where the runner is on it. */
  width: number;
  runnerX: number;
  frames: number;
  distance: number;
  speed: number;
  /** Height of the runner above its cruise height, and its speed upward. */
  height: number;
  velocity: number;
  airborne: boolean;
  jumpHeld: boolean;
  jumpCleared: boolean;
  dropping: boolean;
  duckHeld: boolean;
  /** 0 when the runner stands, 1 when it is down. */
  duck: number;
  obstacles: Obstacle[];
  nextX: number;
  lastKinds: ObstacleKind[];
  /** How much of the field shows: the ground unrolls after the first jump. */
  reveal: number;
  /** Frames left of the flash of the score at a new stage or hundred. */
  flash: number;
  /** Frames left of the night. */
  night: number;
  /** Frames since the end of the run. */
  over: number;
  best: number;
  newBest: boolean;
};

export function seededRandom(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    // The low bits of this generator repeat early.
    return (state >>> 8) / 0x1000000;
  };
}

export const scoreOf = (distance: number) => Math.floor(distance * POINTS_PER_UNIT);

export const stageAt = (x: number) =>
  Math.min(STAGES.length - 1, Math.max(0, Math.floor(x / STAGE_LENGTH)));

const narrowness = (width: number) => Math.min(1, (width / FULL_WIDTH) * NARROW_FACTOR);

export function resizeRun(run: Run, width: number): void {
  run.width = width;
  run.runnerX = Math.min(84, Math.max(46, width * 0.16));
}

export function createRun(
  bodies: readonly Body[],
  random: () => number,
  width: number,
  best: number,
): Run {
  const run: Run = {
    status: "idle",
    bodies,
    random,
    width,
    runnerX: 0,
    frames: 0,
    distance: 0,
    speed: START_SPEED,
    height: 0,
    velocity: 0,
    airborne: false,
    jumpHeld: false,
    jumpCleared: false,
    dropping: false,
    duckHeld: false,
    duck: 0,
    obstacles: [],
    nextX: 0,
    lastKinds: [],
    reveal: 0,
    flash: 0,
    night: 0,
    over: 0,
    best,
    newBest: false,
  };
  resizeRun(run, width);
  return run;
}

function begin(run: Run): void {
  Object.assign(run, {
    status: "running",
    frames: 0,
    distance: 0,
    speed: START_SPEED * narrowness(run.width),
    height: 0,
    velocity: 0,
    airborne: false,
    dropping: false,
    duck: 0,
    obstacles: [],
    nextX: 0,
    lastKinds: [],
    reveal: 1,
    flash: 0,
    night: 0,
    over: 0,
    newBest: false,
  } satisfies Partial<Run>);
}

/** Whether a press starts a new run: a press that was meant for the jump must not. */
export const canRestart = (run: Run) => run.status === "over" && run.over >= RESTART_FRAMES;

export function restart(run: Run): void {
  if (run.status === "over") begin(run);
}

const bodyOf = (run: Run) => run.bodies[stageAt(run.distance)]!;

function jump(run: Run): void {
  const swims = bodyOf(run).swims;
  run.velocity = (JUMP_VELOCITY + run.speed / 10) * (swims ? WATER_VELOCITY : 1);
  run.airborne = true;
  run.jumpCleared = false;
  run.dropping = false;
}

export function pressJump(run: Run): void {
  if (run.status === "over") {
    if (canRestart(run)) begin(run);
    return;
  }
  run.jumpHeld = true;
  if (run.status === "idle") {
    run.status = "intro";
    jump(run);
  } else if (run.status === "running" && !run.airborne && !run.duckHeld) {
    jump(run);
  }
}

export function releaseJump(run: Run): void {
  run.jumpHeld = false;
}

export function holdDuck(run: Run, held: boolean): void {
  if (held && !run.duckHeld && run.airborne && run.status === "running") {
    run.dropping = true;
    run.velocity = -1;
  }
  if (!held) run.dropping = false;
  run.duckHeld = held;
}

/** One step of the height of a jump. Shared with `framesAbove`, so both follow one curve. */
function fly(
  state: Pick<Run, "height" | "velocity" | "jumpCleared" | "jumpHeld" | "dropping">,
  gravity: number,
): void {
  state.height += state.velocity * STEP * (state.dropping ? DROP_FACTOR : 1);
  state.velocity -= gravity * STEP;
  if (state.height > MIN_JUMP) state.jumpCleared = true;
  const cut = state.height > MAX_JUMP || (!state.jumpHeld && state.jumpCleared);
  if (cut) state.velocity = Math.min(state.velocity, RELEASE_VELOCITY);
}

/** For how many frames a full jump keeps the lowest point of an animal above a height. */
export function framesAbove(height: number, speed: number, body: Body): number {
  const state = {
    height: 0,
    velocity: (JUMP_VELOCITY + speed / 10) * (body.swims ? WATER_VELOCITY : 1),
    jumpCleared: false,
    jumpHeld: true,
    dropping: false,
  };
  let frames = 0;
  do {
    fly(state, GRAVITY * (body.swims ? WATER_GRAVITY : 1));
    if (state.height + body.cruise > height) frames += STEP;
  } while (state.height > 0);
  return frames;
}

const topOf = (boxes: readonly Box[]) => Math.max(...boxes.map(([, bottom, , h]) => bottom + h));

const lengthOf = (body: Body) =>
  Math.max(...body.stand.map(([x, , w]) => x + w)) - Math.min(...body.stand.map(([x]) => x));

const lowestOf = (kind: ObstacleKind) => Math.min(...kind.boxes.map(([, bottom]) => bottom));

/** The three heights of a creature that flies: jump it, duck under it, or let it pass. */
export function flyerHeights(kind: ObstacleKind, body: Body): [low: number, middle: number, high: number] {
  const up = body.cruise + topOf(body.stand);
  const down = topOf(body.duck);
  const under = lowestOf(kind);
  return [4, down + (up - down) * 0.45 - under, up + 5 - under];
}

function pickKind(run: Run, x: number): ObstacleKind {
  const [a, b] = run.lastKinds;
  const kinds = STAGES[stageAt(x)]!.kinds.filter(
    (kind) => !(kind === a && kind === b) && (!kind.flies || x >= FLYERS_FROM),
  );
  return kinds[Math.floor(run.random() * kinds.length)]!;
}

/** Move a place out of the clear stretch around a change of animal. */
function clearOfMorph(x: number, width: number, speed: number): number {
  const change = Math.round((x + width / 2) / STAGE_LENGTH);
  if (change < 1 || change >= STAGES.length) return x;
  const at = change * STAGE_LENGTH;
  const after = at + CLEAR_AFTER_FRAMES * speed;
  return x + width > at - CLEAR_BEFORE && x < after ? after : x;
}

function spawn(run: Run): void {
  const { speed, random } = run;
  let x = clearOfMorph(run.nextX, 0, speed);
  let kind = pickKind(run, x);
  let count = 1 + Math.floor(random() * kind.group);
  const moved = clearOfMorph(x, kind.width * count, speed);
  if (moved !== x) {
    x = moved;
    kind = pickKind(run, x);
    count = 1;
  }
  const body = run.bodies[stageAt(x)]!;
  const length = lengthOf(body);
  // A group is never longer than a full jump of this animal, with some frames to spare.
  const reach = speed * (framesAbove(kind.height, speed, body) - 7) - length;
  while (count > 1 && kind.width * count > reach) count--;
  const width = kind.width * count;
  const heights = kind.flies ? flyerHeights(kind, body) : [0];
  run.obstacles.push({
    kind,
    x,
    y: heights[Math.floor(random() * heights.length)]!,
    count,
    width,
    drift: kind.flies ? (random() < 0.5 ? -FLYER_DRIFT : FLYER_DRIFT) : 0,
  });
  run.lastKinds = [kind, ...run.lastKinds].slice(0, 2);
  // A long animal needs a longer stretch to land and jump again.
  const gap = width * speed + (kind.flies ? MIN_FLYER_GAP : MIN_GAP) * GAP_FACTOR + length;
  run.nextX = x + width + gap * (1 + random() * (MAX_GAP_FACTOR - 1));
}

export function hits(run: Run): boolean {
  const body = bodyOf(run);
  const down = run.duck > 0.5 && !run.airborne;
  const boxes = down ? body.duck : body.stand;
  const base = down ? 0 : body.cruise + run.height;
  for (const { kind, x, y, count } of run.obstacles) {
    if (x > run.distance + 80 || x + kind.width * count < run.distance - 80) continue;
    for (let i = 0; i < count; i++) {
      const left = x + i * kind.width - run.distance;
      for (const [ox, ob, ow, oh] of kind.boxes) {
        for (const [bx, bb, bw, bh] of boxes) {
          if (
            bx < left + ox + ow &&
            bx + bw > left + ox &&
            base + bb < y + ob + oh &&
            base + bb + bh > y + ob
          )
            return true;
        }
      }
    }
  }
  return false;
}

/** Whether the runner changes animal now: from 0 just after the change to 1 when it is complete. */
export function morphOf(run: Run): number {
  const stage = stageAt(run.distance);
  if (stage === 0) return 1;
  return Math.min(1, (run.distance - stage * STAGE_LENGTH) / (run.speed * MORPH_FRAMES));
}

/** Advance the game by STEP frames. */
export function stepRun(run: Run): void {
  run.frames += STEP;
  if (run.status === "over") {
    run.over += STEP;
    return;
  }
  if (run.airborne) {
    fly(run, GRAVITY * (bodyOf(run).swims ? WATER_GRAVITY : 1));
    if (run.height <= 0) {
      run.height = 0;
      run.velocity = 0;
      run.airborne = false;
      run.dropping = false;
      if (run.jumpHeld && run.status === "running" && !run.duckHeld) jump(run);
    }
  }
  if (run.status === "intro") {
    // The ground unrolls when the first jump lands, and then the run starts.
    if (!run.airborne) run.reveal = Math.min(1, run.reveal + STEP / REVEAL_FRAMES);
    if (run.reveal === 1) begin(run);
    return;
  }
  if (run.status !== "running") return;

  const down = run.duckHeld && !run.airborne ? 1 : 0;
  run.duck += (down - run.duck) * 0.4;

  const before = scoreOf(run.distance);
  run.distance += run.speed * STEP;
  const limit = MAX_SPEED * narrowness(run.width);
  run.speed = Math.min(limit, run.speed + ACCELERATION * STEP);
  const score = scoreOf(run.distance);
  run.flash = Math.max(0, run.flash - STEP);
  run.night = Math.max(0, run.night - STEP);
  if (score > before && score % STAGE_POINTS === 0) run.flash = FLASH_FRAMES;
  if (score > before && score % NIGHT_EVERY === 0) run.night = NIGHT_FRAMES;

  for (const obstacle of run.obstacles) obstacle.x -= obstacle.drift * STEP;
  run.obstacles = run.obstacles.filter((o) => o.x + o.width > run.distance - run.runnerX - 20);
  const edge = run.distance + run.width - run.runnerX + 10;
  if (run.frames >= CLEAR_FRAMES) {
    run.nextX = Math.max(run.nextX, run.obstacles.length ? 0 : edge);
    if (run.nextX <= edge) spawn(run);
  }

  if (hits(run)) {
    run.status = "over";
    run.over = 0;
    run.newBest = score > run.best;
    run.best = Math.max(run.best, score);
  }
}

/** The best score as it was stored, or 0 for anything that is not a score. */
export function parseBest(stored: string | null): number {
  const value = Number(stored);
  return Number.isSafeInteger(value) && value > 0 ? value : 0;
}
