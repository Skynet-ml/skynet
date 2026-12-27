/**
 * The construction marks of the evolution figure, as a draughtsman lays them down before the
 * ink: compass circles on the head, the shoulder and the hip, and the crosshair of the pen.
 * Every circle sits on a real place of the animal and moves with it.
 *
 * The animals do not need these marks: leave them out and the figure is complete.
 */

import type { Animal, Part, Warp } from "./evolution-poses.ts";

type Circle = [x: number, y: number, r: number];

/** The places on one animal that the circles follow. */
type Anchors = { head: Circle; shoulder: Circle; hip: Circle };

const ANCHORS: Record<string, Anchors> = {
  haikouichthys: {
    head: [152, 80, 13],
    shoulder: [106, 80, 15],
    hip: [66, 80, 8],
  },
  eusthenopteron: {
    head: [156, 81, 14],
    shoulder: [122, 81, 18],
    hip: [84, 81, 11],
  },
  tiktaalik: {
    head: [149, 90, 12],
    shoulder: [116, 91, 6.5],
    hip: [66, 92, 5.5],
  },
  acanthostega: {
    head: [156, 78, 15],
    shoulder: [120, 84, 9],
    hip: [64, 85, 8.5],
  },
  dimetrodon: {
    head: [161, 95, 15],
    shoulder: [124, 102, 10],
    hip: [66, 103, 11],
  },
  thrinaxodon: {
    head: [156, 81, 14],
    shoulder: [120, 87, 10],
    hip: [58, 88, 11],
  },
  morganucodon: {
    head: [144, 92, 13],
    shoulder: [116, 100, 7],
    hip: [68, 99, 12],
  },
  proconsul: {
    head: [150, 48, 15],
    shoulder: [122, 76, 12],
    hip: [61, 85, 13],
  },
  australopithecus: {
    head: [110, 54, 11],
    shoulder: [101, 79, 7],
    hip: [94, 107, 9.5],
  },
  "homo-sapiens": {
    head: [95, 20.5, 8.5],
    shoulder: [94, 47, 6.5],
    hip: [94, 88, 7.5],
  },
};

const PEN = 8;
const PEN_GAP = 2.7;

const r = (v: number) => Math.round(v * 10) / 10;

const ring = (x: number, y: number, size: number) =>
  `M${r(x - size)} ${r(y)}a${r(size)} ${r(size)} 0 1 0 ${r(2 * size)} 0a${r(size)} ${r(size)} 0 1 0 ${r(-2 * size)} 0`;

/** The crosshair of the pen: four short arms round an open centre. */
export function penMark(x: number, y: number): string {
  const arm = PEN - PEN_GAP;
  return `M${r(x - PEN)} ${r(y)}h${r(arm)}M${r(x + PEN_GAP)} ${r(y)}h${r(arm)}M${r(x)} ${r(y - PEN)}v${r(arm)}M${r(x)} ${r(y + PEN_GAP)}v${r(arm)}`;
}

/** The circles of one animal, moved with its body: x, y and radius of each. */
function circlesOf(animal: Animal, warp: Warp | undefined): number[][] {
  const { head, shoulder, hip } = ANCHORS[animal.key]!;
  const body = animal.parts.find((p) => p.role === "body")!;
  const skull = animal.parts.find((p) => p.role === "head") ?? body;
  const at = (part: Part, [x, y, radius]: Circle) => {
    const out = Float64Array.of(x, y);
    warp?.(part, out);
    return [out[0]!, out[1]!, radius];
  };
  return [at(skull, head), at(body, shoulder), at(body, hip)];
}

/** The circles as path data, `t` (0 → 1, already eased) of the way from one animal to the next. */
export function jointCircles(from: Animal, warp?: Warp, to: Animal = from, t = 0): string {
  const b = circlesOf(to, to === from ? warp : undefined);
  return circlesOf(from, warp)
    .map((circle, i) => {
      const [x, y, radius] = circle.map((v, k) => v + (b[i]![k]! - v) * t);
      return ring(x!, y!, radius!);
    })
    .join("");
}
