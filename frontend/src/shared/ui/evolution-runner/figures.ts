/**
 * The animals of the evolution figure as runners: how large each one is in the game, what
 * it can hit, and how it is drawn at a moment. All of it comes from the drawn animals, so a
 * new drawing needs no change here. No DOM.
 */

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { ANIMALS } from "../evolution-animals.ts";
import {
  buildEvolution,
  morphFrame,
  restFrame,
  type Animal,
  type FramePart,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "../evolution-poses.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { buildScene } from "../evolution-scene.ts";
import type { Body } from "./engine.ts";
import type { Box } from "./obstacles.ts";

const MAX_LENGTH = 66;
const MAX_HEIGHT = 40;
const MAX_UPRIGHT_HEIGHT = 54;
/** Swimmers keep this far above the sea bed. */
const CRUISE = 17;
/** A gait clock starts here: earlier, the scene still eases out of the still pose. */
export const CLOCK_START = 1000;

const COLUMNS = 6;
// The runner hits a little less than what is drawn, so a near miss is a miss.
const FORGIVE = 2;

// A walker flattens itself to duck. An upright one slides on its back, feet first.
const SQUASH = 0.64;
const STRETCH = 1.08;
const SLIDE = (-62 * Math.PI) / 180;

/** One animal, in the units of the game from the units of its drawing. */
export type Figure = {
  scale: number;
  /** The place on the drawing that is put at the runner's place, on the ground. */
  cx: number;
  baseY: number;
  cruise: number;
  upright: boolean;
  /** How far a slide sinks the drawing below its feet. */
  sink: number;
  body: Body;
};

export type Troupe = {
  figures: Figure[];
  bodies: Body[];
  /** The parts of the animal of a stage, `morph` of the way out of the one before. */
  frame: (stage: number, morph: number, clockMs: number, ducks: boolean) => FramePart[];
};

/** The place of a point of an upright animal that slides, `duck` of the way down. */
function slide(x: number, y: number, duck: number): [number, number] {
  const c = Math.cos(SLIDE * duck);
  const s = Math.sin(SLIDE * duck);
  return [x * c - y * s, x * s + y * c];
}

/** Boxes round the points in columns, with heights up from the lowest point. */
function boxesOf(points: Array<[number, number]>): { boxes: Box[]; lowest: number } {
  const xs = points.map(([x]) => x);
  const lowest = Math.max(...points.map(([, y]) => y));
  const left = Math.min(...xs) + FORGIVE;
  const step = (Math.max(...xs) - FORGIVE - left) / COLUMNS;
  const boxes: Box[] = [];
  for (let i = 0; i < COLUMNS; i++) {
    const from = left + i * step;
    const ys = points.filter(([x]) => x >= from && x <= from + step).map(([, y]) => y);
    if (!ys.length) continue;
    const top = lowest - Math.min(...ys) - FORGIVE;
    const bottom = lowest - Math.max(...ys) + FORGIVE;
    if (top > bottom) boxes.push([from, bottom, step, top - bottom]);
  }
  return { boxes, lowest };
}

function figureOf(animal: Animal, clearance: number, groundY: number): Figure {
  // A sail, a spear and other details have no name, and pass through what they touch.
  const named = animal.parts.filter((part) => part.role && part.cls === "outline");
  const solid: Array<[number, number]> = [];
  for (const { dense } of named) {
    for (let i = 0; i < dense.length; i += 2) solid.push([dense[i]!, dense[i + 1]!]);
  }
  const xs = solid.map(([x]) => x);
  const ys = solid.map(([, y]) => y);
  const x0 = Math.min(...xs);
  const x1 = Math.max(...xs);
  const bottom = Math.max(...ys);
  const tall = bottom - Math.min(...ys);
  const upright = tall > 1.2 * (x1 - x0);
  // The whole drawing counts for the size: a thin tail makes a long animal.
  const along = animal.parts.flatMap(({ dense }) => [...dense].filter((_, i) => i % 2 === 0));
  const length = Math.max(...along) - Math.min(...along);
  const scale = Math.min(MAX_LENGTH / length, (upright ? MAX_UPRIGHT_HEIGHT : MAX_HEIGHT) / tall);
  const cx = (x0 + x1) / 2;
  const swims = clearance > 3;
  const cruise = swims ? CRUISE : 0;

  const placed = solid.map(([x, y]): [number, number] => [(x - cx) * scale, (y - bottom) * scale]);
  const lowered = placed.map(([x, y]): [number, number] =>
    upright ? slide(x, y, 1) : swims ? [x, y] : [x * STRETCH, y * SQUASH],
  );
  const down = boxesOf(lowered);
  return {
    scale,
    cx,
    baseY: groundY - clearance,
    cruise,
    upright,
    sink: upright ? down.lowest : 0,
    body: { cruise, swims, stand: boxesOf(placed).boxes, duck: down.boxes },
  };
}

export function buildTroupe(): Troupe {
  const evolution = buildEvolution(ANIMALS);
  const { animals, transitions } = evolution;
  // The game has its own world. A first rest this long keeps the scene on its flat sea bed
  // at time 0, so its warp gives only the way each animal moves.
  const scene = buildScene(evolution, { firstHoldMs: 8000, holdMs: 0, morphMs: 1 });
  const gait = (index: number, clockMs: number) => scene.warp(index, 0, clockMs);

  const figures = animals.map((animal, index) => {
    let lowest = -Infinity;
    for (const part of animal.parts) {
      const xy = part.dense.slice();
      gait(index, CLOCK_START)?.(part, xy);
      for (let i = 1; i < xy.length; i += 2) lowest = Math.max(lowest, xy[i]!);
    }
    return figureOf(animal, scene.groundY - lowest, scene.groundY);
  });

  return {
    figures,
    bodies: figures.map((figure) => figure.body),
    // Legs that run would push through the ground during a slide.
    frame: (stage, morph, clockMs, ducks) =>
      stage === 0 || morph >= 1
        ? restFrame(
            animals[stage]!,
            ducks && figures[stage]!.upright ? undefined : gait(stage, clockMs),
          )
        : morphFrame(
            transitions[stage - 1]!,
            morph,
            gait(stage - 1, clockMs),
            gait(stage, clockMs),
          ),
  };
}

/** Lay the drawing of an animal on the ground of the game: the arguments of a canvas transform. */
export function placeFigure(
  troupe: Troupe,
  stage: number,
  morph: number,
  duck: number,
): { matrix: [number, number, number, number, number, number]; scale: number } {
  const to = troupe.figures[stage]!;
  const from = troupe.figures[Math.max(0, stage - 1)]!;
  const mix = (pick: (figure: Figure) => number) => pick(from) + (pick(to) - pick(from)) * morph;
  const scale = mix((f) => f.scale);
  const cx = mix((f) => f.cx);
  const baseY = mix((f) => f.baseY);
  // A swimmer ducks to the sea bed.
  const lift = mix((f) => f.cruise) * (1 - duck);
  let [a, b, c, d, drop] = [1, 0, 0, 1, 0];
  if (to.upright) {
    [a, b] = slide(1, 0, duck);
    [c, d] = slide(0, 1, duck);
    drop = to.sink * duck;
  } else if (!to.cruise) {
    a = 1 + (STRETCH - 1) * duck;
    d = 1 + (SQUASH - 1) * duck;
  }
  [a, b, c, d] = [a * scale, b * scale, c * scale, d * scale];
  return { matrix: [a, b, c, d, -a * cx - c * baseY, -b * cx - d * baseY - lift - drop], scale };
}
