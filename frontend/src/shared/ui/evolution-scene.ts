/**
 * The world of the evolution figure: one journey out of the sea, up the beach,
 * across the land, and upright.
 *
 * The figure stays in the middle of its box and the world passes under it. The
 * camera follows the ground under the animal, so the ground line stays under the
 * feet. The sea falls away as the first legs form: the bed itself rises only a little,
 * because a long animal on a steep beach is pulled out of shape.
 *
 * The world is a plate too: ruled lines, a scale of even ticks under the ground that shows
 * the travel, and a few plants made of straight lines and circles.
 *
 * Each animal also moves the way it travels: the fish bend in a wave from head to
 * tail, the four-legged animals swing their legs in a trot, the upright ones stride.
 * The movement is a warp on the points of the animal, so it keeps going while one
 * animal flows into the next. The last animal, the human, runs the last stretch,
 * then slows down and stands exactly as authored: the journey ends there, and the
 * still figure of other screens matches it.
 *
 * Time is in the native milliseconds of the morph timeline (see evolution-morph.tsx).
 */

import type { PartRole } from "./evolution-animals.ts";
import type { Animal, Evolution, Part, Warp } from "./evolution-poses.ts";

/** How an animal travels. Lengths are in the units of the 200x160 figure box. */
type Gait = {
  /** How far above the ground the lowest point of the animal rests (a swimmer floats). */
  clearance: number;
  /** One full stroke or stride. */
  cycleMs: number;
  /** How far a hind limb swings to each side, in radians. */
  swing: number;
  /** The same for a fore limb, when it differs. */
  foreSwing?: number;
  /** Share of its length that a limb shortens by while it swings forward, so the foot clears the ground. */
  lift: number;
  /** How far the body rises and falls with each step. */
  bob: number;
  /** The wave that runs down the body or the tail: its height at `to`, growing from none at `from`. */
  wave?: { amp: number; from: number; to: number; length: number };
  /** How far a knee folds while its leg swings forward, in radians: a runner's heel comes up behind. */
  knee?: number;
  /** How high a runner leaves the ground between two steps. */
  hop?: number;
  /** How far a runner leans forward, in radians. */
  lean?: number;
  /** The limb that carries something, so it does not swing. */
  holds?: PartRole;
  /** How far that limb lifts what it carries off the ground while the animal moves, in radians. */
  carry?: number;
  /** How far the carried thing tips forward in the hand, in radians. */
  tip?: number;
};

const DEG = Math.PI / 180;

const GAITS: Record<string, Gait> = {
  haikouichthys: {
    clearance: 15,
    cycleMs: 290,
    swing: 0,
    lift: 0,
    bob: 0.5,
    wave: { amp: 3, from: 140, to: 30, length: 88 },
  },
  eusthenopteron: {
    clearance: 8,
    cycleMs: 330,
    swing: 14 * DEG,
    lift: 0,
    bob: 0.5,
    wave: { amp: 3.4, from: 140, to: 24, length: 92 },
  },
  tiktaalik: {
    clearance: 0,
    cycleMs: 380,
    swing: 24 * DEG,
    lift: 0.1,
    bob: 0.5,
    wave: { amp: 2.6, from: 96, to: 20, length: 80 },
  },
  acanthostega: {
    clearance: 0,
    cycleMs: 380,
    swing: 19 * DEG,
    lift: 0.1,
    bob: 0.6,
    wave: { amp: 2.6, from: 84, to: 12, length: 72 },
  },
  dimetrodon: {
    clearance: 0,
    cycleMs: 430,
    swing: 15 * DEG,
    lift: 0.1,
    bob: 0.8,
    wave: { amp: 2.2, from: 62, to: 4, length: 72 },
  },
  thrinaxodon: {
    clearance: 0,
    cycleMs: 310,
    swing: 21 * DEG,
    lift: 0.12,
    bob: 0.7,
    wave: { amp: 2, from: 56, to: 8, length: 56 },
  },
  morganucodon: {
    clearance: 0,
    cycleMs: 250,
    swing: 24 * DEG,
    lift: 0.14,
    bob: 0.6,
    wave: { amp: 2.4, from: 58, to: 6, length: 56 },
  },
  proconsul: { clearance: 0, cycleMs: 400, swing: 13 * DEG, lift: 0.07, bob: 1 },
  australopithecus: {
    clearance: 0,
    cycleMs: 440,
    swing: 12 * DEG,
    foreSwing: 8 * DEG,
    lift: 0.06,
    bob: 0.7,
  },
  "homo-sapiens": {
    clearance: 0,
    cycleMs: 340,
    swing: 30 * DEG,
    foreSwing: 24 * DEG,
    lift: 0.03,
    bob: 0,
    knee: 62 * DEG,
    hop: 1.5,
    lean: 7 * DEG,
    holds: "fore-near",
    carry: 20 * DEG,
    tip: 6 * DEG,
  },
};

/** A trot, and an upright stride: the two limbs of a diagonal move together. */
const LIMB_PHASE: Partial<Record<PartRole, number>> = {
  "fore-near": 0,
  "hind-far": 0,
  "fore-far": Math.PI,
  "hind-near": Math.PI,
};

/** The durations of the morph timeline that the scene follows. */
export type SceneTimeline = {
  firstHoldMs: number;
  holdMs: number;
  morphMs: number;
  /** The rest of each animal after the first, where it is not `holdMs`. */
  holdsMs?: readonly number[];
  /** The start of the first rest, when the fish is still being drawn and nothing moves. */
  drawMs?: number;
};

// The animal travels this far for each millisecond, until the human slows down to stand.
const SPEED = 0.3;
// The human runs on for this long after it forms, and slows to a stand over the last part of it.
const RUN_MS = 440;
const SETTLE_MS = 240;
// A knee starts to fold a little before its foot leaves the ground, and is straight again to land.
const KNEE_LEAD = 0.5;
// The world and the animal start to move over this long, from the still first pose.
const START_RAMP_MS = 140;

// The sea bed lies this far under the land.
export const SEA_BED = -18;
// The sea surface over the bed at the start, and at the end, a little under the land.
export const SEA_DEPTH = 86;
export const SEA_LEVEL = -1.2;
// The gentle rise and fall of the land.
const HILL = 1.1;
const HILL_LENGTH = 21;

// The world is drawn this far past the two sides of the 200-unit figure box.
export const SCENE_MARGIN = 86;

const r = (v: number) => Math.round(v * 10) / 10;

export function smoothstep(u: number): number {
  const c = Math.min(1, Math.max(0, u));
  return c * c * (3 - 2 * c);
}

type Limb = {
  px: number;
  py: number;
  phase: number;
  swing: number;
  /** The knee, for a leg that folds. */
  knee?: { x: number; y: number };
};

/** The limb that holds something: its joint, its hand, and the parts that the hand holds. */
type Hold = { role: PartRole; px: number; py: number; hx: number; hy: number; held: Set<Part> };

// A hand is this wide: what it holds is not farther back than that from its tip.
const HAND = 6;

type Seated = {
  gait: Gait;
  /** How far down the animal moves to rest on the ground of the scene. */
  dy: number;
  limbs: Map<Part, Limb>;
  hold?: Hold;
};

export function lowest(animal: Animal): number {
  let y = -Infinity;
  for (const p of animal.parts) {
    for (let i = 1; i < p.dense.length; i += 2) y = Math.max(y, p.dense[i]!);
  }
  return y;
}

/** The knee of a leg: half way down from the joint, in the middle of the outline at that height. */
function kneeOf(part: Part, px: number, py: number): { x: number; y: number } {
  let foot = py;
  for (let i = 1; i < part.dense.length; i += 2) foot = Math.max(foot, part.dense[i]!);
  const y = (py + foot) / 2;
  let sum = 0;
  let count = 0;
  for (let i = 0; i < part.dense.length; i += 2) {
    if (Math.abs(part.dense[i + 1]! - y) > 3) continue;
    sum += part.dense[i]!;
    count++;
  }
  return { x: count ? sum / count : px, y };
}

/** The hand of a limb: the point of its outline that is farthest from the joint. */
function handOf(part: Part, px: number, py: number): { hx: number; hy: number } {
  let hx = px;
  let hy = py;
  let far = 0;
  for (let i = 0; i < part.dense.length; i += 2) {
    const d = Math.hypot(part.dense[i]! - px, part.dense[i + 1]! - py);
    if (d > far) {
      far = d;
      hx = part.dense[i]!;
      hy = part.dense[i + 1]!;
    }
  }
  return { hx, hy };
}

function seat(animal: Animal, baseline: number): Seated {
  const gait = GAITS[animal.key];
  if (!gait) throw new Error(`No gait for ${animal.key}`);
  const pivots = new Map<PartRole, Limb>();
  let hold: Hold | undefined;
  for (const p of animal.parts) {
    const phase = p.role ? LIMB_PHASE[p.role] : undefined;
    if (!p.role || phase === undefined) continue;
    const { x: px, y: py } = p.joint;
    if (p.role === gait.holds) {
      hold = { role: p.role, px, py, ...handOf(p, px, py), held: new Set() };
      continue;
    }
    const fore = p.role.startsWith("fore");
    pivots.set(p.role, {
      px,
      py,
      phase,
      swing: fore ? (gait.foreSwing ?? gait.swing) : gait.swing,
      knee: gait.knee && !fore ? kneeOf(p, px, py) : undefined,
    });
  }
  const limbs = new Map<Part, Limb>();
  for (const p of animal.parts) {
    const limb = p.host ? pivots.get(p.host) : undefined;
    if (limb) limbs.set(p, limb);
  }
  // What the hand holds has no name and lies in front of the hand: the hand itself and the spear.
  // The inner lines of a limb, the body or the head have no name either, but they stay on it.
  if (hold) {
    const onLimb = (p: Part) => p.cls === "detail" && p.host !== null;
    for (const p of animal.parts) {
      if (p.role || onLimb(p) || p.cx <= hold.hx - HAND) continue;
      hold.held.add(p);
      // The shaft passes near the other arm, but it must not swing with it.
      limbs.delete(p);
    }
  }
  return { gait, dy: baseline - gait.clearance - lowest(animal), limbs, hold };
}

/**
 * The timeline of the opening animation. The fish is drawn first, and the animals do not rest
 * for an even beat: the finished fish, the sail of Dimetrodon and the ape hold long enough to
 * be read in clean ink, and the animals between them pass. The human is complete at 2478 ms.
 */
export const EVOLUTION_TIMELINE = {
  firstHoldMs: 740,
  drawMs: 500,
  holdMs: 16,
  holdsMs: [16, 16, 16, 210, 16, 16, 190, 16],
  morphMs: 138,
} as const satisfies SceneTimeline;

/** The drawn world. The sea parts are drawn from the surface down, and the rest from the land. */
export type SceneArt = {
  /** The body of the sea, to fill. The land covers it below the bed. */
  water: string;
  /** The sea surface. */
  surface: string;
  /** Short level marks in the water, which pass the fish as it swims. */
  marks: string;
  /** Everything under the ground line, to fill with the colour of the page. */
  land: string;
  /** The ground line, from the sea bed up the beach and over the land. */
  ground: string;
  /** Even ticks under the ground line, so the ground reads as moving. */
  ticks: string;
  /** Weeds, reeds, ferns, grass, stones and one cycad. */
  plants: string;
};

export type Scene = {
  /** The height on the figure box of the ground line under the animal. */
  groundY: number;
  /** When the human stands and all movement stops. */
  durationMs: number;
  art: SceneArt;
  /** The translation of the world layers at a time. */
  camera: (elapsedMs: number) => { x: number; y: number };
  /** The height of the sea surface in the world at a time: it falls as the animals leave it. */
  sea: (elapsedMs: number) => number;
  /**
   * The movement of animal `index` at a time, or nothing when it is at rest as authored.
   * `clockMs` is the real time since the start: a timeline that plays faster or slower
   * moves the world at its own speed, but the legs keep a natural pace.
   */
  warp: (index: number, elapsedMs: number, clockMs?: number) => Warp | undefined;
  /** How far the animal travelled. */
  travel: (elapsedMs: number) => number;
  /** The height of the ground at a place in the world (the land is 0, the sea bed is below). */
  elevation: (worldX: number) => number;
  /** Where the sea ends. */
  shoreX: number;
  /** Where each animal is in the world at the middle of its rest. */
  stops: number[];
};

export function buildScene(evolution: Evolution, timeline: SceneTimeline): Scene {
  const { animals } = evolution;
  const { firstHoldMs, morphMs, drawMs = 0 } = timeline;
  const holdOf = (i: number) => timeline.holdsMs?.[i - 1] ?? timeline.holdMs;
  // When each animal is complete.
  const formed = [0];
  for (let i = 1; i < animals.length; i++) {
    formed.push(formed[i - 1]! + (i === 1 ? firstHoldMs : holdOf(i - 1)) + morphMs);
  }
  const durationMs = formed[animals.length - 1]! + RUN_MS;
  const settleStart = durationMs - SETTLE_MS;

  // The human is the reference: it ends as authored, so the still figure matches the last frame.
  const baseline = lowest(animals[animals.length - 1]!);
  const groundY = baseline + 1;
  const seated = animals.map((animal) => seat(animal, baseline));

  const travel = (e: number) => {
    const go = Math.min(e, settleStart) - drawMs;
    if (go <= 0) return 0;
    const run = go < START_RAMP_MS ? go ** 2 / (2 * START_RAMP_MS) : go - START_RAMP_MS / 2;
    const u = Math.min(1, Math.max(0, (e - settleStart) / SETTLE_MS));
    return SPEED * (run + SETTLE_MS * u * (1 - u / 2));
  };
  const rests = animals.map((_, i) =>
    i === 0
      ? firstHoldMs / 2
      : formed[i]! + (i < animals.length - 1 ? holdOf(i) : timeline.holdMs) / 2,
  );
  const stops = rests.map(travel);
  const end = travel(durationMs);
  const step = (stops[4]! - stops[1]!) / 3;

  // The beach starts under the second fish and reaches the land before the fifth animal.
  const beachFrom = stops[1]! - 0.48 * step;
  const beachTo = beachFrom + 3.57 * step;
  const elevation = (x: number) => {
    const land = smoothstep((x - beachTo) / 60) * smoothstep((end - 34 - x) / 70);
    return (
      SEA_BED * (1 - smoothstep((x - beachFrom) / (beachTo - beachFrom))) +
      HILL * land * Math.sin((x - beachTo) / HILL_LENGTH)
    );
  };
  let shoreX = beachFrom;
  while (elevation(shoreX) < SEA_LEVEL) shoreX += 0.25;

  const camera = (e: number) => {
    const x = travel(e);
    return { x: r(100 - x), y: r(groundY + elevation(x)) };
  };

  // The third animal wades with its back out of the water, and the fourth stands at the water's edge.
  const sea = (e: number) => {
    const fallen = smoothstep((e - rests[1]!) / (rests[3]! - rests[1]!));
    return r(SEA_BED + SEA_DEPTH + (SEA_LEVEL - SEA_BED - SEA_DEPTH) * fallen);
  };

  const warp = (index: number, e: number, clockMs: number = e): Warp | undefined => {
    const { gait, dy, limbs, hold } = seated[index]!;
    // The movement dies away at the rate the human slows down, so the feet do not slide
    // and it ends in the authored pose.
    const slowing = Math.min(1, Math.max(0, (e - settleStart) / SETTLE_MS));
    const k = smoothstep((clockMs - drawMs) / START_RAMP_MS) * (1 - slowing);
    if (index === animals.length - 1 && dy === 0 && k === 0) return undefined;
    const phase = (2 * Math.PI * clockMs) / gait.cycleMs;
    // A runner is in the air when its legs are apart, and lowest when a leg is under it.
    const rise = k * (gait.bob * Math.sin(2 * phase) - (gait.hop ?? 0) * Math.sin(phase) ** 2);
    // A runner leans into its run.
    const lean = k * (gait.lean ?? 0);
    const tc = Math.cos(lean);
    const ts = Math.sin(lean);
    const at = travel(e);
    const here = elevation(at);
    // A runner lifts what it carries: the arm turns up at the shoulder, and the hand takes
    // the carried thing with it and tips it forward.
    const raise = -k * (gait.carry ?? 0);
    const rc = Math.cos(raise);
    const rs = Math.sin(raise);
    const tipped = k * (gait.tip ?? 0);
    const pc = Math.cos(tipped);
    const ps = Math.sin(tipped);
    const wave = gait.wave;
    const waveAt = (x: number) => {
      if (!wave) return 0;
      const along = Math.min(1, Math.max(0, (wave.from - x) / (wave.from - wave.to)));
      return k * wave.amp * along ** 1.4 * Math.sin(2 * Math.PI * (x / wave.length) + phase);
    };
    return (part, xy) => {
      const limb = limbs.get(part);
      let c = 1;
      let s = 0;
      let reach = 1;
      let fold = 0;
      if (limb) {
        const stride = phase + limb.phase;
        const angle = -k * limb.swing * Math.sin(stride);
        c = Math.cos(angle);
        s = Math.sin(angle);
        reach = 1 - k * gait.lift * Math.max(0, Math.cos(stride));
        if (limb.knee) fold = k * (gait.knee ?? 0) * Math.max(0, Math.cos(stride + KNEE_LEAD));
      }
      for (let i = 0; i < xy.length; i += 2) {
        let x = xy[i]!;
        let y = xy[i + 1]!;
        if (limb) {
          let lx = x - limb.px;
          let ly = (y - limb.py) * reach;
          if (fold && limb.knee) {
            // The shin turns back about the knee; a short band at the knee keeps the outline in one piece.
            const kx = limb.knee.x - limb.px;
            const ky = (limb.knee.y - limb.py) * reach;
            const turn = fold * smoothstep((ly - ky + 4) / 8);
            const dx = lx - kx;
            const down = ly - ky;
            lx = kx + dx * Math.cos(turn) - down * Math.sin(turn);
            ly = ky + dx * Math.sin(turn) + down * Math.cos(turn);
          }
          x = limb.px + lx * c - ly * s;
          y = limb.py + lx * s + ly * c;
        } else if (hold && raise) {
          if (part.role === hold.role || (part.cls === "detail" && part.host === hold.role)) {
            const lx = x - hold.px;
            const ly = y - hold.py;
            x = hold.px + lx * rc - ly * rs;
            y = hold.py + lx * rs + ly * rc;
          } else if (hold.held.has(part)) {
            const ax = hold.hx - hold.px;
            const ay = hold.hy - hold.py;
            const lx = x - hold.hx;
            const ly = y - hold.hy;
            x = hold.px + ax * rc - ay * rs + lx * pc - ly * ps;
            y = hold.py + ax * rs + ay * rc + lx * ps + ly * pc;
          }
        }
        // A limb rides the wave at its joint, so the wave does not bend it.
        y += waveAt(limb ? limb.px : x) + rise + dy;
        const ox = x - 100;
        const oy = y - groundY;
        x = 100 + ox * tc - oy * ts;
        // A foot or a fin that swings down presses flat on the ground; it does not go into it.
        y = Math.min(groundY + ox * ts + oy * tc, groundY - 1);
        // Each point rides the ground under it, so a long animal follows the beach it climbs
        // and no part of it sinks into a slope.
        xy[i] = x;
        xy[i + 1] = y - (elevation(at + x - 100) - here);
      }
    };
  };

  return {
    groundY,
    durationMs,
    art: drawWorld(elevation, end, (kit) => plantJourney(kit, shoreX, stops, end)),
    camera,
    sea,
    warp,
    travel,
    elevation,
    shoreX,
    stops,
  };
}

// The ticks of the ground scale: every fifth one is long.
const TICK = 8;

/** The things that stand on the ground, each drawn at a place in the world. */
export type PlantKit = Record<"reeds" | "stone" | "fern", (x: number, size: number) => void> & {
  cycad: (x: number, height: number, size: number) => void;
};

/** Draw the world once. Heights go down the page, so a height is the negative of an elevation. */
export function drawWorld(
  elevation: (x: number) => number,
  end: number,
  plant: (kit: PlantKit) => void,
): SceneArt {
  const left = -100 - SCENE_MARGIN - 20;
  const right = end + 100 + SCENE_MARGIN + 20;
  const y = (x: number) => -elevation(x);

  let ground = "";
  for (let x = left; x <= right; x += 4) ground += `${ground ? "L" : "M"}${r(x)} ${r(y(x))}`;
  const land = `${ground}V200H${r(left)}Z`;

  // The first land comes into view while the sea is still high, so the sea spans the whole world.
  const surface = `M${r(left)} 0H${r(right)}`;
  const water = `${surface}V${SEA_DEPTH + 40}H${r(left)}Z`;
  let marks = "";
  for (let n = 0, x = left; x < right; n++, x += 26) marks += `M${r(x)} ${[14, 50, 32][n % 3]}h9`;

  let ticks = "";
  for (let n = Math.ceil(left / TICK); n * TICK <= right; n++) {
    ticks += `M${n * TICK} ${r(y(n * TICK))}v${n % 5 ? 3 : 7}`;
  }

  let plants = "";
  const line = (x: number, dx: number, height: number) => {
    plants += `M${r(x)} ${r(y(x))}L${r(x + dx)} ${r(y(x) - height)}`;
  };
  const reeds = (x: number, height: number) => {
    line(x, 0, height);
    line(x + 5, 0, height * 0.6);
  };
  const stone = (x: number, size: number) => {
    plants += `M${r(x - size)} ${r(y(x))}a${size} ${size} 0 0 1 ${2 * size} 0`;
  };
  const fern = (x: number, size: number) => {
    for (const lean of [-0.8, 0, 0.8]) line(x, lean * size, size * (1 - 0.25 * Math.abs(lean)));
  };
  // A cycad: a stem and five fronds, each one arc of a circle.
  const cycad = (x: number, height: number, size: number) => {
    line(x, 0, height);
    const crown = `M${r(x)} ${r(y(x) - height)}`;
    for (const [out, down] of [
      [-1, 0.9],
      [-1.2, 0],
      [0.35, -1.1],
      [1.2, 0],
      [1, 0.9],
    ] as const) {
      plants += `${crown}a${size} ${size} 0 0 ${out < 0 ? 0 : 1} ${r(out * size)} ${r(down * size)}`;
    }
  };

  plant({ reeds, stone, fern, cycad });
  return { water, surface, marks, land, ground, ticks, plants };
}

/** What the ten-animal journey passes. */
function plantJourney(
  { reeds, stone, fern, cycad }: PlantKit,
  shoreX: number,
  stops: number[],
  end: number,
) {
  const [fish, lobeFin, , , sail, burrower, shrew, ape, lucy] = stops as [
    number,
    number,
    number,
    number,
    number,
    number,
    number,
    number,
    number,
  ];
  reeds(fish - 74, 22);
  stone(fish + 66, 4);
  reeds(lobeFin + 40, 16);
  reeds(shoreX - 6, 18);
  fern(sail + 30, 12);
  stone(burrower + 34, 4);
  fern(shrew + 44, 9);
  cycad(ape + 112, 24, 13);
  stone(lucy + 30, 3);
  // The open land that the human runs over.
  fern(end - 84, 9);
  stone(end + 66, 4);
}
