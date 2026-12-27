/**
 * The short stories of the evolution figure. Each one takes two of the ten animals from one
 * way to move to the next. They play in a fixed cycle: each start of the app shows the next one.
 *
 * Every animal moves for as long as it shows. A foot on the ground goes back exactly as fast
 * as the ground does: its place comes from the distance travelled, and the leg bends at the
 * knee to reach it. The next animal is first constructed on the ground ahead. The animal walks
 * into that drawing, and there the ink moves over in one beat.
 *
 * Time is in real milliseconds. A story can be shorter or longer, but a walk keeps its pace.
 *
 * The launch of an optimization is one long story of all ten animals. It plays the same way, in
 * fast motion, so there its milliseconds are shorter than real ones.
 */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { ANIMALS } from "./evolution-animals.ts";
import type { PartRole } from "./evolution-animals.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { buildEvolution } from "./evolution-poses.ts";
import type { Animal, Evolution, Part, Warp } from "./evolution-poses.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { SEA_BED, SEA_DEPTH, SEA_LEVEL, drawWorld, lowest, smoothstep } from "./evolution-scene.ts";
import type { PlantKit, Scene } from "./evolution-scene.ts";

type Timing = Pick<
  Story,
  "lengthMs" | "inkedMs" | "switchesMs" | "switchMs" | "leadMs" | "clearMs"
> & { goOnMs: number };

type StoryDef = {
  animals: readonly string[];
  /** The story starts in the sea. The animal of this index walks out of it. */
  landAt?: number;
  /** What stands on the ground, at places counted from the start of the story. */
  plants: (kit: PlantKit) => void;
};

/**
 * In the order of the cycle: from fin to limb, out of the water, to the first mammals, up on two
 * legs, and to us. The upright ape ends one story and starts the next.
 */
export const STORIES: readonly StoryDef[] = [
  {
    animals: ["eusthenopteron", "tiktaalik"],
    landAt: 1,
    plants: ({ reeds, stone, fern }) => {
      reeds(-70, 22);
      stone(64, 4);
      reeds(118, 18);
      reeds(196, 16);
      stone(272, 4);
      fern(326, 11);
      reeds(392, 14);
    },
  },
  {
    animals: ["acanthostega", "dimetrodon"],
    landAt: 1,
    plants: ({ reeds, stone, fern, cycad }) => {
      reeds(-84, 20);
      stone(58, 4);
      reeds(112, 16);
      fern(214, 11);
      cycad(290, 26, 13);
      stone(350, 4);
      fern(404, 12);
    },
  },
  {
    animals: ["thrinaxodon", "morganucodon"],
    plants: ({ stone, fern, cycad }) => {
      cycad(-88, 26, 13);
      fern(70, 12);
      stone(128, 4);
      cycad(196, 24, 13);
      fern(262, 10);
      stone(318, 4);
      fern(372, 11);
    },
  },
  {
    animals: ["proconsul", "australopithecus"],
    plants: ({ stone, fern, cycad }) => {
      cycad(-92, 34, 15);
      cycad(112, 30, 14);
      fern(168, 10);
      stone(226, 3);
      fern(300, 8);
      stone(372, 4);
    },
  },
  {
    animals: ["australopithecus", "homo-sapiens"],
    plants: ({ stone, fern, cycad }) => {
      cycad(-96, 32, 15);
      fern(74, 9);
      stone(132, 3);
      cycad(204, 28, 14);
      fern(276, 8);
      stone(346, 4);
    },
  },
];

/** The full length of a story, up to the exit fade. The last animal then goes on as it is. */
export const STORY_MS = 3780;
// The animal that leaves the sea wades this long before it is on dry land.
const WADE_MS = 560;

/** The first animal is inked, then the ink moves over at the switch. */
const STORY_TIMING: Timing = {
  lengthMs: STORY_MS,
  inkedMs: 640,
  switchesMs: [1760],
  switchMs: 440,
  leadMs: 620,
  clearMs: 140,
  goOnMs: 4000,
};

/** All ten animals on the line to us, for the start of an optimization. */
const LAUNCH: StoryDef = {
  animals: ANIMALS.map(({ key }) => key),
  landAt: 2,
  plants: ({ reeds, stone, fern, cycad }) => {
    reeds(-70, 22);
    stone(34, 4);
    reeds(96, 18);
    reeds(172, 16);
    stone(226, 4);
    fern(268, 11);
    cycad(324, 26, 13);
    stone(372, 4);
    fern(420, 12);
    cycad(486, 30, 14);
    fern(540, 10);
    stone(588, 4);
    cycad(652, 28, 14);
    fern(716, 9);
    stone(774, 4);
  },
};

// One even beat for each animal. The construction of the next one fills the time between two
// switches, so there is always an animal ahead to run into.
const LAUNCH_FIRST_MS = 900;
const LAUNCH_BEAT_MS = 640;
const LAUNCH_TIMING: Timing = {
  lengthMs: 6700,
  inkedMs: 640,
  switchesMs: LAUNCH.animals.slice(1).map((_, i) => LAUNCH_FIRST_MS + i * LAUNCH_BEAT_MS),
  switchMs: 280,
  leadMs: 300,
  clearMs: 60,
  // A slow submit keeps the splash up, and the human runs on.
  goOnMs: 20_000,
};

type Step = {
  /** One full stride. A leg is on the ground for the share `duty` of it. */
  cycleMs: number;
  /** How far the animal travels in one cycle. */
  stride: number;
  duty: number;
  /** How far a foot lifts as it comes forward. */
  lift: number;
  /** How far the heel comes up behind, and the toes in front, in radians. */
  push: number;
  land: number;
  /** Where each foot touches down, as a share of the cycle. */
  order: Partial<Record<PartRole, number>>;
  /** How far in front of its joint each foot stands at the middle of its step. */
  under: Partial<Record<PartRole, number>>;
  /** The far legs are drawn this far forward; a walk brings them back under the body. */
  far: number;
};

type Move = {
  clearance: number;
  cycleMs: number;
  /** The distance of one cycle. */
  stride: number;
  /** How uneven that distance is within a cycle: 0 is even, 1 stops once in each cycle. */
  surge?: number;
  step?: Step;
  /** The wave that runs back along the body, growing from none at `from` to `amp` at `to`. */
  wave?: { amp: number; from: number; to: number; length: number };
  /** The rise and fall of the hips and of the shoulders at a share of the cycle, down the page. */
  sway: (cycle: number) => readonly [hips: number, shoulders: number];
  /** Fins and arms swing about their joint, in radians. */
  swing?: Partial<Record<PartRole, (cycle: number) => number>>;
  lean?: number;
  /** The arm that carries a spear. */
  carries?: boolean;
};

const DEG = Math.PI / 180;
const wave = (cycle: number, amp: number, at = 0) => amp * Math.cos(2 * Math.PI * (cycle - at));

// A walk puts down a hind foot, then the fore foot of the same side, then the other side.
const WALK: Step["order"] = {
  "hind-near": 0,
  "fore-near": 0.25,
  "hind-far": 0.5,
  "fore-far": 0.75,
};
const TWO_LEGS: Step["order"] = { "hind-near": 0, "hind-far": 0.5 };

type StepShape = Omit<Step, "order"> & { order?: Step["order"] };

/** A four-legged walk: hips and shoulders sink in turn, each as its own foot takes the weight. */
const walk = (shape: StepShape, weight: number, tail?: Move["wave"]): Move => ({
  clearance: 0,
  cycleMs: shape.cycleMs,
  stride: shape.stride,
  step: { order: WALK, ...shape },
  wave: tail,
  sway: (c) => [wave(2 * c, weight, 0.16), wave(2 * c, weight, 0.66)],
});

/** Two legs: the body is low when both feet are down, and high over one leg. */
const upright = (shape: StepShape, weight: number, sink: number, lean: number): Move => ({
  clearance: 0,
  cycleMs: shape.cycleMs,
  stride: shape.stride,
  step: { order: TWO_LEGS, ...shape },
  sway: (c) => {
    const fall = sink + wave(2 * c, weight, 0.1);
    return [fall, fall];
  },
  lean,
});

const MOVES: Record<string, Move> = {
  haikouichthys: {
    clearance: 20,
    cycleMs: 460,
    stride: 52,
    wave: { amp: 9, from: 150, to: 30, length: 104 },
    sway: (c) => [wave(c, 1, 0.3), wave(c, 1.4, 0.3)],
  },
  eusthenopteron: {
    clearance: 18,
    cycleMs: 520,
    stride: 60,
    wave: { amp: 9, from: 158, to: 24, length: 112 },
    sway: (c) => [wave(c, 1, 0.3), wave(c, 1.2, 0.3)],
    swing: {
      "fore-near": (c) => wave(c, 24 * DEG),
      "hind-near": (c) => wave(c, 20 * DEG, 0.25),
    },
  },
  // It rows itself up the shore: both front fins take the weight and push, then reach.
  tiktaalik: {
    clearance: 0,
    cycleMs: 680,
    stride: 28,
    surge: 0.7,
    step: {
      cycleMs: 680,
      stride: 28,
      duty: 0.62,
      lift: 6,
      push: 0,
      land: 0,
      order: { "fore-near": 0, "fore-far": 0.04, "hind-near": 0.1, "hind-far": 0.5 },
      under: { "hind-near": 13, "fore-near": 12, "hind-far": 13, "fore-far": 12 },
      far: -10,
    },
    wave: { amp: 4, from: 92, to: 20, length: 96 },
    sway: (c) => [wave(c, 1.4, 0.7), 1.5 + wave(c, 5, 0.81)],
  },
  acanthostega: walk(
    {
      cycleMs: 700,
      stride: 30,
      duty: 0.66,
      lift: 3.5,
      push: 14 * DEG,
      land: 4 * DEG,
      under: { "hind-near": 13, "fore-near": 11, "hind-far": 18, "fore-far": 20 },
      far: -5,
    },
    1.6,
    { amp: 5, from: 78, to: 12, length: 90 },
  ),
  dimetrodon: walk(
    {
      cycleMs: 680,
      stride: 30,
      duty: 0.66,
      lift: 3,
      push: 10 * DEG,
      land: 5 * DEG,
      under: { "hind-near": 10, "fore-near": 3, "hind-far": 6, "fore-far": 4 },
      far: -6,
    },
    1.6,
    { amp: 4, from: 60, to: 4, length: 90 },
  ),
  thrinaxodon: walk(
    {
      cycleMs: 560,
      stride: 28,
      duty: 0.64,
      lift: 3,
      push: 12 * DEG,
      land: 5 * DEG,
      under: { "hind-near": 7.5, "fore-near": 3, "hind-far": 6, "fore-far": 12 },
      far: -6,
    },
    1.5,
    { amp: 4, from: 50, to: 8, length: 80 },
  ),
  morganucodon: walk(
    {
      cycleMs: 300,
      stride: 20,
      duty: 0.6,
      lift: 3,
      push: 12 * DEG,
      land: 3 * DEG,
      under: { "hind-near": 7, "fore-near": 7, "hind-far": 12, "fore-far": 12 },
      far: 0,
    },
    1.3,
    { amp: 6, from: 54, to: 4, length: 74 },
  ),
  proconsul: walk(
    {
      cycleMs: 760,
      stride: 48,
      duty: 0.64,
      lift: 5,
      push: 18 * DEG,
      land: 6 * DEG,
      under: { "hind-near": 22, "fore-near": 14, "hind-far": 18, "fore-far": 14 },
      far: -8,
    },
    2,
  ),
  australopithecus: {
    ...upright(
      {
        cycleMs: 740,
        stride: 50,
        duty: 0.6,
        lift: 3,
        push: 28 * DEG,
        land: 12 * DEG,
        under: { "hind-near": -1, "hind-far": -1 },
        far: -4,
      },
      1.4,
      0.6,
      3 * DEG,
    ),
    swing: {
      "fore-near": (c) => wave(c, 24 * DEG, 0.05) + 4 * DEG,
      "fore-far": (c) => wave(c, 24 * DEG, 0.55) + 8 * DEG,
    },
  },
  "homo-sapiens": {
    ...upright(
      {
        cycleMs: 780,
        stride: 68,
        duty: 0.6,
        lift: 5,
        push: 42 * DEG,
        land: 18 * DEG,
        under: { "hind-near": -2, "hind-far": -2 },
        far: -4,
      },
      1.8,
      2.2,
      3 * DEG,
    ),
    swing: { "fore-far": (c) => wave(c, 28 * DEG, 0.55) },
    carries: true,
  },
};

type Point = readonly [x: number, y: number];

/** The knee (or elbow) and the ankle (or wrist) inside each drawn limb. */
const BONES: Record<string, Partial<Record<PartRole, readonly [Point, Point]>>> = {
  acanthostega: {
    "fore-near": [
      [120, 100],
      [132, 106],
    ],
    "fore-far": [
      [140.5, 97],
      [158, 101.6],
    ],
    "hind-near": [
      [78, 94],
      [74, 103],
    ],
    "hind-far": [
      [90, 92.5],
      [103, 101.5],
    ],
  },
  dimetrodon: {
    "fore-near": [
      [122, 109],
      [124.5, 119],
    ],
    "fore-far": [
      [141, 114],
      [146, 117],
    ],
    "hind-near": [
      [76, 110],
      [75, 119],
    ],
    "hind-far": [
      [91, 105.5],
      [95.5, 118],
    ],
  },
  thrinaxodon: {
    "fore-near": [
      [119, 101],
      [121.5, 108],
    ],
    "fore-far": [
      [135.5, 103.5],
      [145, 105],
    ],
    "hind-near": [
      [71, 101],
      [67, 107],
    ],
    "hind-far": [
      [84, 94.5],
      [87.5, 105.5],
    ],
  },
  morganucodon: {
    "fore-near": [
      [121, 107.5],
      [127, 110.5],
    ],
    "fore-far": [
      [136, 108],
      [147, 110],
    ],
    "hind-near": [
      [80, 103],
      [75, 110.5],
    ],
    "hind-far": [
      [99, 104],
      [103, 110.5],
    ],
  },
  proconsul: {
    "fore-near": [
      [125.5, 100],
      [133, 121],
    ],
    "fore-far": [
      [144.8, 104],
      [155, 114],
    ],
    "hind-near": [
      [89, 104],
      [80, 121.6],
    ],
    "hind-far": [
      [102, 88],
      [105, 117],
    ],
  },
  australopithecus: {
    "hind-near": [
      [101.7, 126.4],
      [96, 141],
    ],
    "hind-far": [
      [113.3, 126],
      [109.7, 141],
    ],
  },
  "homo-sapiens": {
    "hind-near": [
      [98.2, 112.6],
      [92.2, 141],
    ],
    "hind-far": [
      [109.6, 112.6],
      [107.6, 141],
    ],
  },
};

type Limb = {
  part: Part;
  role: PartRole;
  joint: Point;
  /** The far legs stand this far from where they are drawn. */
  dx: number;
  knee?: Point;
  /** The ankle, or for a fin its tip. */
  end: Point;
  heel: number;
  toe: number;
  sole: number;
  /** The spear and the hand that holds it. */
  held?: Set<Part>;
};

function limbsOf(animal: Animal, move: Move): Map<PartRole, Limb> {
  const limbs = new Map<PartRole, Limb>();
  for (const part of animal.parts) {
    const { role } = part;
    if (!role || role === "body" || role === "head") continue;
    let sole = -Infinity;
    let end: Point = [part.joint.x, part.joint.y];
    let reach = 0;
    for (let i = 0; i < part.dense.length; i += 2) {
      const [x, y] = [part.dense[i]!, part.dense[i + 1]!];
      sole = Math.max(sole, y);
      const d = Math.hypot(x - part.joint.x, y - part.joint.y);
      if (d > reach) [reach, end] = [d, [x, y]];
    }
    let heel = Infinity;
    let toe = -Infinity;
    for (let i = 0; i < part.dense.length; i += 2) {
      if (part.dense[i + 1]! < sole - 0.5) continue;
      heel = Math.min(heel, part.dense[i]!);
      toe = Math.max(toe, part.dense[i]!);
    }
    const bones = BONES[animal.key]?.[role];
    limbs.set(role, {
      part,
      role,
      joint: [part.joint.x, part.joint.y],
      dx: role.endsWith("far") ? (move.step?.far ?? 0) : 0,
      knee: bones?.[0],
      end: bones?.[1] ?? end,
      heel,
      toe,
      sole,
    });
  }
  const hand = limbs.get("fore-near");
  if (move.carries && hand) {
    // The inner lines of a limb, the body or the head have no role, but they stay on it.
    const onLimb = (p: Part) => p.cls === "detail" && p.host !== null;
    hand.held = new Set(
      animal.parts.filter((p) => !p.role && !onLimb(p) && p.cx > hand.end[0] - 6),
    );
  }
  return limbs;
}

/** How far a cycle got, with the surge of an animal that pushes itself along. */
function distance(move: Move, cycle: number): number {
  const surge = move.surge ?? 0;
  if (!surge) return move.stride * cycle;
  const turn = 2 * Math.PI * (cycle - (move.step?.duty ?? 0) / 2);
  return move.stride * (cycle + (surge * Math.sin(turn)) / (2 * Math.PI));
}

/** A foot at a share of its own cycle: how far along and up it is from mid step, and its pitch. */
function footAt(move: Move, step: Step, cycle: number, down: number) {
  const own = (((cycle - down) % 1) + 1) % 1;
  const start = cycle - own;
  // The place on the ground comes from the distance travelled, so the foot cannot slide.
  const mid = distance(move, start + step.duty / 2);
  if (own < step.duty) {
    const s = own / step.duty;
    return {
      x: mid - distance(move, cycle),
      up: 0,
      pitch: step.push * smoothstep((s - 0.55) / 0.45) - step.land * (1 - smoothstep(s / 0.2)),
    };
  }
  const u = (own - step.duty) / (1 - step.duty);
  const back = mid - distance(move, start + step.duty);
  const front = distance(move, start + 1 + step.duty / 2) - distance(move, start + 1);
  // It leaves and lands at the speed of the ground.
  const slope = -move.stride * (1 - step.duty);
  const x =
    back * (1 + 2 * u) * (1 - u) ** 2 +
    front * u * u * (3 - 2 * u) +
    slope * (u * (1 - u) ** 2 - u * u * (1 - u));
  return {
    x,
    up: step.lift * Math.sin(Math.PI * u),
    pitch: step.push + (-step.land - step.push) * smoothstep(u * 1.25),
  };
}

const turned = (x: number, y: number, a: number): [number, number] => [
  x * Math.cos(a) - y * Math.sin(a),
  x * Math.sin(a) + y * Math.cos(a),
];

const LEAST_REACH = 0.78;

/** Where the knee goes when the ankle has to be at `end`; `side` keeps it on the side it is drawn. */
function kneeAt(joint: Point, end: Point, thigh: number, shin: number, side: number): Point {
  const [dx, dy] = [end[0] - joint[0], end[1] - joint[1]];
  const far = Math.hypot(dx, dy) || 1;
  // A leg that cannot quite reach stretches a little: its foot stays where it is. One with its
  // foot close under it points out to the side, so it looks shorter and does not fold up.
  const reach = far / (thigh + shin);
  const k = Math.max(Math.min(1, reach / LEAST_REACH), reach);
  const [a, b] = [thigh * k, shin * k];
  const along = (far * far + a * a - b * b) / (2 * far);
  const out = side * Math.sqrt(Math.max(0, a * a - along * along));
  return [joint[0] + (dx * along - dy * out) / far, joint[1] + (dy * along + dx * out) / far];
}

const angle = (a: Point, b: Point) => Math.atan2(b[1] - a[1], b[0] - a[0]);

/**
 * How far a point is past the joint `at` between two bones, 0 → 1, from `before` in front of the
 * joint to `after` behind it. The outline bends over that length, so it stays in one piece.
 */
function past(
  x: number,
  y: number,
  a: Point,
  at: Point,
  b: Point,
  before: number,
  after: number,
): number {
  const [ta, tb] = [angle(a, at), angle(at, b)];
  const nx = Math.cos(ta) + Math.cos(tb);
  const ny = Math.sin(ta) + Math.sin(tb);
  const off = ((x - at[0]) * nx + (y - at[1]) * ny) / (Math.hypot(nx, ny) || 1);
  return smoothstep((off + before) / (before + after));
}

type Bend = (x: number, y: number) => [number, number];

const span = (a: Point, b: Point) => Math.hypot(b[0] - a[0], b[1] - a[1]);

/** The smallest turn that has the same effect. */
const least = (a: number) => a - 2 * Math.PI * Math.round(a / (2 * Math.PI));

/** How far an ankle can bend from its drawn angle. */
const ANKLE = 38 * DEG;

/**
 * The bend that takes a leg from its drawn bones to new ones. Each point turns about the ankle,
 * then about the knee, then about the hip. A mean of moved points would pinch the leg.
 */
function legBend(
  limb: Limb,
  knee: Point,
  to: { joint: Point; end: Point },
  pitch: number,
  inAir: boolean,
): Bend {
  const { joint, end } = limb;
  const [thigh, shin] = [span(joint, knee), span(knee, end)];
  const side = limb.role.startsWith("hind") ? -1 : 1;
  const bent = kneeAt(to.joint, to.end, thigh, shin, side);
  const upper = least(angle(to.joint, bent) - angle(joint, knee));
  const lower = least(angle(bent, to.end) - angle(knee, end));
  const foot: Point = [(limb.heel + limb.toe) / 2, limb.sole];
  // The sole is past the ankle in full, so it stays flat on the ground.
  const ankle = limb.sole - end[1];
  const about = (p: Point, by: Point, a: number): Point => {
    const [x, y] = turned(p[0] - by[0], p[1] - by[1], a);
    return [by[0] + x, by[1] + y];
  };
  const free = least(pitch - lower);
  // In the air the foot hangs from the shin. On the ground its pitch is the one of the step.
  const foldedAnkle = inAir ? Math.min(ANKLE, Math.max(-ANKLE, free)) : free;
  const bend = (p: Point, k: number, f: number): Point =>
    about(about(about(p, end, f * foldedAnkle), knee, k * least(lower - upper)), joint, upper);
  // What a stretched leg still lacks at its ankle.
  const at = bend(end, 1, 1);
  const lack: Point = [to.end[0] - at[0], to.end[1] - at[1]];
  const move: Point = [to.joint[0] - joint[0], to.joint[1] - joint[1]];
  return (x, y) => {
    const k = past(x, y, joint, knee, end, thigh * 0.5, shin * 0.6);
    const f = past(x, y, knee, end, foot, shin * 0.5, ankle * 0.8);
    const [px, py] = bend([x, y], k, f);
    const along = smoothstep(
      ((x - joint[0]) * (end[0] - joint[0]) + (y - joint[1]) * (end[1] - joint[1])) /
        span(joint, end) ** 2,
    );
    const w = Math.max(along, f);
    return [px + move[0] + (lack[0] - move[0]) * w, py + move[1] + (lack[1] - move[1]) * w];
  };
}

/** The bend of a fin that has no knee: it turns, and gets longer or shorter but not wider. */
function finBend(limb: Limb, to: { joint: Point; end: Point }): Bend {
  const { joint, end } = limb;
  const [drawn, wanted] = [angle(joint, end), angle(to.joint, to.end)];
  const k = span(to.joint, to.end) / span(joint, end);
  return (x, y) => {
    const [along, out] = turned(x - joint[0], y - joint[1], -drawn);
    const [px, py] = turned(along * k, out, wanted);
    return [to.joint[0] + px, to.joint[1] + py];
  };
}

type Mover = { animal: Animal; move: Move; dy: number; limbs: Map<PartRole, Limb> };

/**
 * The movement of one animal at a point of its cycle, before the slope of the ground: its body
 * sways, waves and leans, and each leg bends from the moved joint to its foot on the ground.
 */
function pose({ move, dy, limbs }: Mover, cycle: number, groundY: number): Warp {
  const [hips, shoulders] = move.sway(cycle);
  const hipX = limbs.get("hind-near")?.joint[0] ?? 66;
  const foreX = limbs.get("fore-near")?.joint[0] ?? 122;
  // The upright ones have both joints over each other, so their body moves as one.
  const length = Math.max(foreX - hipX, 40);
  const lean = move.lean ?? 0;
  const body = (x: number, y: number): [number, number] => {
    const at = Math.min(1.5, Math.max(-0.3, (x - hipX) / length));
    let down = dy + hips + (shoulders - hips) * at;
    if (move.wave) {
      const { amp, from, to, length } = move.wave;
      const along = Math.min(1, Math.max(0, (from - x) / (from - to)));
      down += amp * along ** 1.5 * Math.sin(2 * Math.PI * (x / length + cycle));
    }
    const [lx, ly] = turned(x - 100, y + down - groundY, lean);
    return [100 + lx, groundY + ly];
  };

  const bends = new Map<PartRole, Bend>();
  const { step } = move;
  for (const limb of limbs.values()) {
    const joint = body(limb.joint[0] + limb.dx, limb.joint[1]);
    const down = step?.order[limb.role];
    if (step && down !== undefined) {
      const foot = footAt(move, step, cycle, down);
      const under = step.under[limb.role] ?? 0;
      const dx = limb.joint[0] + limb.dx + under - limb.end[0] + foot.x;
      // The foot turns about its toes as the heel comes up, and about its heel as it lands.
      const pivot = foot.pitch > 0 ? limb.toe : limb.heel;
      const [ax, ay] = turned(limb.end[0] - pivot, limb.end[1] - limb.sole, foot.pitch);
      const to = {
        joint,
        end: [pivot + ax + dx, limb.sole + ay + dy - foot.up] as Point,
      };
      bends.set(
        limb.role,
        limb.knee ? legBend(limb, limb.knee, to, foot.pitch, foot.up > 0) : finBend(limb, to),
      );
      continue;
    }
    const turn = (move.swing?.[limb.role]?.(cycle) ?? 0) + lean;
    bends.set(limb.role, (x, y) => {
      const [px, py] = turned(x - limb.joint[0], y - limb.joint[1], turn);
      return [joint[0] + px, joint[1] + py];
    });
  }

  // A walker lifts its spear off the ground; it rocks a little with the arm that holds it.
  const hand = limbs.get("fore-near");
  const held = hand?.held;
  if (hand && held) {
    const raise = -6 * DEG + wave(cycle, 5 * DEG, 0.05);
    const tip = 5 * DEG + wave(cycle, 2 * DEG, 0.05);
    const joint = body(...hand.joint);
    const arm: Bend = (x, y) => {
      const [px, py] = turned(x - hand.joint[0], y - hand.joint[1], raise);
      return [joint[0] + px, joint[1] + py];
    };
    const grip = arm(...hand.end);
    bends.set(hand.role, arm);
    return (part, xy) => {
      const limb = part.host ? bends.get(part.host) : undefined;
      each(xy, (x, y) => {
        if (!held.has(part)) return limb ? limb(x, y) : body(x, y);
        const [px, py] = turned(x - hand.end[0], y - hand.end[1], tip);
        return [grip[0] + px, grip[1] + py];
      });
    };
  }
  return (part, xy) => each(xy, (part.host && bends.get(part.host)) || body);
}

function each(xy: Float64Array, move: Bend) {
  for (let i = 0; i < xy.length; i += 2) {
    const [x, y] = move(xy[i]!, xy[i + 1]!);
    xy[i] = x;
    xy[i + 1] = y;
  }
}

export type Story = Pick<Scene, "groundY" | "art" | "camera" | "sea" | "travel"> & {
  evolution: Evolution;
  /** The animals without their inner lines, for the pale outline of the construction. */
  outlines: readonly Animal[];
  /** The full length. The last animal then goes on as it is until `endMs`. */
  lengthMs: number;
  endMs: number;
  /** When the first animal is inked. */
  inkedMs: number;
  /** When the ink starts to move to each next animal, how long it takes, and how long before that its construction starts. */
  switchesMs: readonly number[];
  switchMs: number;
  leadMs: number;
  /** How long the construction takes to clear once the ink is complete. */
  clearMs: number;
  /** The movement of an animal at a time. Its place is the middle of the figure box. */
  warp: (index: number, ms: number) => Warp;
};

const r = (v: number) => Math.round(v * 100) / 100;

/** The story `index` of the cycle. */
export const buildStory = (index: number): Story => tell(STORIES[index]!, STORY_TIMING);

/** The story of all ten animals. */
export const buildLaunchStory = (): Story => tell(LAUNCH, LAUNCH_TIMING);

function tell(def: StoryDef, { goOnMs, ...timing }: Timing): Story {
  const { switchesMs, switchMs } = timing;
  const endMs = timing.lengthMs + goOnMs;
  const evolution = buildEvolution(
    def.animals.map((key) => ANIMALS.find((animal) => animal.key === key)!),
  );
  // The human of the last story is the reference, so every ground line is at the same height.
  const human = buildEvolution(ANIMALS.slice(-1)).animals[0]!;
  const groundY = lowest(human) + 1;
  const movers = evolution.animals.map((animal): Mover => {
    const move = MOVES[animal.key]!;
    return {
      animal,
      move,
      dy: groundY - 1 - move.clearance - lowest(animal),
      limbs: limbsOf(animal, move),
    };
  });

  // Each animal takes over the step of the one before it, at the middle of the switch.
  const offsets = [0];
  const cycleOf = (i: number, ms: number) => offsets[i]! + ms / movers[i]!.move.cycleMs;
  for (let i = 1; i < movers.length; i++) {
    const mid = switchesMs[i - 1]! + switchMs / 2;
    offsets.push(cycleOf(i - 1, mid) - mid / movers[i]!.move.cycleMs);
  }
  const gone = (i: number, ms: number) => distance(movers[i]!.move, cycleOf(i, ms));

  // Between two switches the world moves with the feet of one animal. In a switch the speed
  // goes over from one to the next, in small steps.
  const STEP_MS = 2;
  const blends = switchesMs.map((from, i) => {
    const table = [0];
    for (let n = 1; (n - 1) * STEP_MS < switchMs; n++) {
      const [a, b] = [from + (n - 1) * STEP_MS, from + n * STEP_MS];
      const share = smoothstep((a + b) / 2 / switchMs - from / switchMs);
      const by = (k: number) => gone(k, b) - gone(k, a);
      table.push(table[n - 1]! + by(i) * (1 - share) + by(i + 1) * share);
    }
    return table;
  });
  const within = (i: number, ms: number) => {
    const at = Math.min(ms, switchMs) / STEP_MS;
    const n = Math.min(Math.floor(at), blends[i]!.length - 2);
    return blends[i]![n]! + (blends[i]![n + 1]! - blends[i]![n]!) * (at - n);
  };
  const travel = (ms: number) => {
    let x = -gone(0, 0);
    for (let i = 0; i < movers.length; i++) {
      const until = switchesMs[i] ?? Infinity;
      const since = i ? switchesMs[i - 1]! + switchMs : 0;
      x += gone(i, Math.min(ms, until)) - (i ? gone(i, since) : 0);
      if (ms <= until) return x;
      x += within(i, ms - until);
      if (ms <= until + switchMs) return x;
    }
    return x;
  };

  const { landAt } = def;
  const landMs = landAt === undefined ? 0 : switchesMs[landAt - 1]! + switchMs + WADE_MS;
  const beachTo = travel(landMs) + 20;
  const beachFrom = beachTo - 190;
  const elevation = (x: number) =>
    landAt === undefined ? 0 : SEA_BED * (1 - smoothstep((x - beachFrom) / (beachTo - beachFrom)));
  const seaFrom = landAt === undefined ? 0 : switchesMs[landAt - 1]! - 120;
  const sea = (ms: number) =>
    landAt === undefined
      ? -SEA_DEPTH
      : r(
          SEA_BED +
            SEA_DEPTH +
            (SEA_LEVEL - SEA_BED - SEA_DEPTH) * smoothstep((ms - seaFrom) / (landMs - seaFrom)),
        );
  const camera = (ms: number) => {
    const x = travel(ms);
    return { x: r(100 - x), y: r(groundY + elevation(x)) };
  };

  const warp = (i: number, ms: number): Warp => {
    const bend = pose(movers[i]!, cycleOf(i, ms), groundY);
    const at = travel(ms);
    const here = elevation(at);
    // A swimmer does not follow the ground under it.
    const rides = movers[i]!.move.clearance === 0;
    return (part, xy) => {
      bend(part, xy);
      for (let k = 0; k < xy.length; k += 2) {
        const y = Math.min(xy[k + 1]!, groundY - 1);
        xy[k + 1] = rides ? y - (elevation(at + xy[k]! - 100) - here) : y;
      }
    };
  };

  return {
    evolution,
    outlines: evolution.animals.map((animal) => ({
      ...animal,
      parts: animal.parts.filter((p) => p.cls !== "detail"),
    })),
    groundY,
    ...timing,
    endMs,
    art: drawWorld(elevation, travel(endMs), def.plants),
    camera,
    sea,
    travel,
    warp,
  };
}

const LAST_STORY_KEY = "skynet.splash.last-story";

/** The story after the one of the last start, in a fixed cycle. */
export function pickStory(): number {
  try {
    const last = Number.parseInt(localStorage.getItem(LAST_STORY_KEY) ?? "", 10);
    const next = last >= 0 && last < STORIES.length ? (last + 1) % STORIES.length : 0;
    localStorage.setItem(LAST_STORY_KEY, String(next));
    return next;
  } catch {
    // Storage is blocked, so each start shows the first story.
    return 0;
  }
}
