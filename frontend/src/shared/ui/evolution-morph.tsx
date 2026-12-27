"use client";

import { useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { ANIMALS } from "@/shared/ui/evolution-animals";
import { jointCircles, penMark } from "@/shared/ui/evolution-guides";
import {
  EVOLUTION_VIEWBOX,
  buildEvolution,
  growthTip,
  inkFrame,
  morphFrame,
  penAt,
  restFrame,
  type Evolution,
  type FramePart,
  type PartFill,
} from "@/shared/ui/evolution-poses";
import { EVOLUTION_TIMELINE, SCENE_MARGIN } from "@/shared/ui/evolution-scene";
import {
  STORIES,
  STORY_MS,
  buildLaunchStory,
  buildStory,
  pickStory,
  type Story,
} from "@/shared/ui/evolution-stories";

const { firstHoldMs: FIRST_HOLD_MS, drawMs: DRAW_MS, morphMs: MORPH_MS } = EVOLUTION_TIMELINE;
const HOLDS_MS: readonly number[] = EVOLUTION_TIMELINE.holdsMs;

/** When the ink starts to move from each animal to the next. */
const INK_MOVES_MS = ANIMALS.slice(1).map(
  (_, i) => FIRST_HOLD_MS + i * MORPH_MS + HOLDS_MS.slice(0, i).reduce((sum, ms) => sum + ms, 0),
);
/** When the human is complete; slow submits keep the overlay up and the human simply stays. */
const HUMAN_MS = INK_MOVES_MS.at(-1)! + MORPH_MS;

// The fish is built in the order of a drawing on paper: the circles first, then a pale outline,
// then the ink along it.
const MARKS_IN_MS = 130;
const PALE_FROM_MS = 60;
const PALE_IN_MS = 110;
const INK_FROM_MS = 150;

// The construction leads and the ink follows: the circles and a pale outline of the next animal
// are in place before the ink is half way there.
const LEAD_MS = 70;
const GUIDES_MOVE_MS = 120;
const GUIDES_IN_MS = 60;
const PALE_LEAD_IN_MS = 50;
const PALE_OUT_MS = 40;

// The animals that hold in clean ink: the fish, Dimetrodon and the ape. The circles clear when
// their ink is complete, and come back with the next animal.
const CLEAN = [0, 4, 7];
const CLEAR_EARLY_MS = 50;
const CLEAR_MS = 90;
// On the human they go for good, so only clean ink runs and stands.
const GUIDES_OUT_FROM_MS = HUMAN_MS - 40;
const GUIDES_OUT_MS = 300;
const EVOLUTION_DURATION_MS = GUIDES_OUT_FROM_MS + GUIDES_OUT_MS;

const clamp01 = (t: number) => Math.min(1, Math.max(0, t));

/** The curve `cubic-bezier(0.4, 0, 0.2, 1)`: a quick start and a soft landing on each figure. */
function ease(t: number): number {
  if (t <= 0 || t >= 1) return clamp01(t);
  let low = 0;
  let high = 1;
  for (let i = 0; i < 14; i++) {
    const s = (low + high) / 2;
    const x = s * (1.2 * (1 - s) * (1 - s) + 0.6 * (1 - s) * s + s * s);
    if (x < t) low = s;
    else high = s;
  }
  const s = (low + high) / 2;
  return s * s * (3 - 2 * s);
}

let evolution: Evolution | null = null;

/**
 * Parsed and paired on first use, so pages that only import the splash pay nothing up front.
 * The run is too quick for the inner lines of the animals, so it goes without them.
 */
function getEvolution(): Evolution {
  evolution ??= buildEvolution(
    ANIMALS.map((animal) => ({
      ...animal,
      parts: animal.parts.filter(([kind]) => kind !== "detail"),
    })),
  );
  return evolution;
}

let human: Evolution | null = null;

/** The human with its inner lines: the still figure, and the end of the run. */
function getHuman(): Evolution {
  human ??= buildEvolution(ANIMALS.slice(-1));
  return human;
}

// The story that ends on the walking human is also the place where the still human stands.
const HUMAN_STORY = STORIES.findIndex(({ animals }) => animals.includes("homo-sapiens"));

let humanStory: Story | null = null;

function getHumanStory(): Story {
  humanStory ??= buildStory(HUMAN_STORY);
  return humanStory;
}

let launchStory: Story | null = null;

function getLaunchStory(): Story {
  launchStory ??= buildLaunchStory();
  return launchStory;
}

type Frame = { parts: FramePart[]; pen: string };

/** `t` of the way through the inking of the fish. */
const inkedAt = (elapsed: number) =>
  ease(clamp01((elapsed - INK_FROM_MS) / (DRAW_MS - INK_FROM_MS)));

/**
 * The ink `elapsed` ms into the timeline; past the end it stays on the human.
 * The pen shows only where ink comes out of it: on the fish, and on the spear of the human.
 */
function frameAt(elapsed: number): Frame {
  const { animals, transitions } = getEvolution();
  if (elapsed < DRAW_MS) {
    const t = inkedAt(elapsed);
    const tip = elapsed < INK_FROM_MS ? null : penAt(animals[0]!, t);
    return { parts: inkFrame(animals[0]!, t), pen: tip ? penMark(...tip) : "" };
  }
  const next = INK_MOVES_MS.findLastIndex((ms) => elapsed >= ms);
  const t = next < 0 ? 1 : (elapsed - INK_MOVES_MS[next]!) / MORPH_MS;
  if (elapsed >= HUMAN_MS) {
    const inner = ease(clamp01((elapsed - HUMAN_MS) / (EVOLUTION_DURATION_MS - HUMAN_MS)));
    return { parts: restFrame(getHuman().animals[0]!, undefined, inner), pen: "" };
  }
  if (t >= 1) return { parts: restFrame(animals[next + 1]!), pen: "" };
  const eased = ease(t);
  const step = [transitions[next]!, eased] as const;
  const tip = next === transitions.length - 1 ? growthTip(...step) : null;
  return { parts: morphFrame(...step), pen: tip ? penMark(...tip) : "" };
}

/** The circles at a time: they arrive on the next animal ahead of its ink. */
function circlesFrame(elapsed: number): string {
  const { animals } = getEvolution();
  const next = INK_MOVES_MS.findLastIndex((ms) => elapsed >= ms - LEAD_MS);
  if (next < 0) return jointCircles(animals[0]!);
  const t = ease(clamp01((elapsed - INK_MOVES_MS[next]! + LEAD_MS) / GUIDES_MOVE_MS));
  return jointCircles(animals[next]!, undefined, animals[next + 1]!, t);
}

const outline = (parts: FramePart[]) => parts.map((part) => part.d).join("");

/** The pale outline that the ink runs into, and how strong it shows. */
function paleFrame(elapsed: number): { d: string; show: number } {
  const next = INK_MOVES_MS.findLastIndex((ms) => elapsed >= ms - LEAD_MS);
  const from = next < 0 ? PALE_FROM_MS : INK_MOVES_MS[next]! - LEAD_MS;
  const rise = next < 0 ? PALE_IN_MS : PALE_LEAD_IN_MS;
  // It leaves when the ink covers it, or when the outline of the animal after it is due.
  const inked = next < 0 ? DRAW_MS : INK_MOVES_MS[next]! + MORPH_MS;
  const end = Math.min(inked, (INK_MOVES_MS[next + 1] ?? Infinity) - LEAD_MS);
  const show = Math.min(clamp01((elapsed - from) / rise), clamp01((end - elapsed) / PALE_OUT_MS));
  if (show === 0) return { d: "", show };
  const animal = getEvolution().animals[next + 1]!;
  return { d: outline(restFrame(animal)), show };
}

/** How strong the circles show at a time. */
function circlesShow(elapsed: number): number {
  let show = 1 - ease(clamp01((elapsed - GUIDES_OUT_FROM_MS) / GUIDES_OUT_MS));
  for (const i of CLEAN) {
    const inked = i === 0 ? DRAW_MS : INK_MOVES_MS[i - 1]! + MORPH_MS;
    const back = INK_MOVES_MS[i]! - LEAD_MS;
    if (elapsed < inked - CLEAR_EARLY_MS || elapsed > back + GUIDES_IN_MS) continue;
    show = Math.max(
      1 - ease(clamp01((elapsed - inked + CLEAR_EARLY_MS) / CLEAR_MS)),
      clamp01((elapsed - back) / GUIDES_IN_MS),
    );
  }
  return show * clamp01(elapsed / MARKS_IN_MS);
}

/** One moment of the figure: its ink, and the construction round it. */
type Shot = Frame & {
  /** The construction stands this far in front of the figure. */
  ahead: number;
  circles: { d: string; show: number };
  pale: { d: string; show: number };
  /** How strong the sea and the land show. */
  world: number;
};

/** The run through all ten animals, `elapsed` ms into its timeline. */
function lineageShot(elapsed: number): Shot {
  return {
    ...frameAt(elapsed),
    ahead: 0,
    circles: { d: circlesFrame(elapsed), show: circlesShow(elapsed) },
    pale: paleFrame(elapsed),
    world: 0,
  };
}

// A story: the sea and the land come up, and the ink of the first animal follows its circles.
const WORLD_IN_MS = 260;
const STORY_INK_FROM_MS = 90;
// The next animal is constructed this far in front (in figure units): the circles first, then
// the pen draws a pale outline. The animal then moves into it.
const AHEAD = 62;
const AHEAD_MARKS_MS = 90;
const AHEAD_PALE_FROM_MS = 90;

/** One moment of a story, `ms` after its start. The last animal goes on for as long as it shows. */
function storyShot(story: Story, ms: number): Shot {
  const { evolution, outlines, inkedMs, switchesMs, switchMs, leadMs, clearMs } = story;
  const { animals, transitions } = evolution;
  const warp = (i: number) => story.warp(i, ms);
  const world = ease(clamp01(ms / WORLD_IN_MS));
  const fade = (from: number, length: number) => clamp01((ms - from) / length);

  // The switch that is under way, or else the last one that is over.
  const next = switchesMs.findLastIndex((from) => ms >= from);
  const t = next < 0 ? 1 : fade(switchesMs[next]!, switchMs);
  const inking = next < 0 && ms < inkedMs;
  const inked = ease(fade(STORY_INK_FROM_MS, inkedMs - STORY_INK_FROM_MS));
  let parts: FramePart[];
  let pen = "";
  if (inking) {
    parts = inkFrame(animals[0]!, inked, warp(0));
    const tip = inked > 0 ? penAt(animals[0]!, inked, warp(0)) : null;
    if (tip) pen = penMark(...tip);
  } else if (t < 1) {
    parts = morphFrame(transitions[next]!, ease(t), warp(next), warp(next + 1));
  } else {
    parts = restFrame(animals[next + 1]!, warp(next + 1));
  }

  // The construction belongs to the animal that is drawn next, until its ink is complete. It
  // then clears, and the animal goes on in clean ink.
  const drawn = switchesMs.findIndex((from) => ms < from + switchMs + clearMs);
  const from = drawn < 0 ? Infinity : switchesMs[drawn]! - leadMs;
  if (ms >= from) {
    const animal = outlines[drawn + 1]!;
    const start = switchesMs[drawn]!;
    const clear = 1 - ease(fade(start + switchMs - clearMs / 2, clearMs));
    const drawing = ease(fade(from + AHEAD_PALE_FROM_MS, leadMs - AHEAD_PALE_FROM_MS));
    const tip = drawing > 0 ? penAt(animal, drawing, warp(drawn + 1)) : null;
    if (tip) pen = penMark(...tip);
    return {
      parts,
      pen,
      ahead: AHEAD * (1 - ease(fade(start - leadMs / 3, leadMs / 3 + switchMs * 0.6))),
      circles: {
        d: jointCircles(animal, warp(drawn + 1)),
        show: clear * fade(from, AHEAD_MARKS_MS),
      },
      pale: {
        d: drawing > 0 ? outline(inkFrame(animal, drawing, warp(drawn + 1))) : "",
        show: clear,
      },
      world,
    };
  }

  const clear = 1 - ease(fade(inkedMs - clearMs / 2, clearMs));
  const first = next < 0 && clear > 0;
  return {
    parts,
    pen,
    ahead: 0,
    circles: first
      ? { d: jointCircles(animals[0]!, warp(0)), show: clear * fade(0, MARKS_IN_MS) }
      : { d: "", show: 0 },
    pale: { d: "", show: 0 },
    world,
  };
}

/** The story that is on the screen, so the setup can go on with it (see `still`). */
let playing: { index: number; startedAt: number; seenAt: number } | null = null;
const HANDOVER_MS = 400;

let picked: number | null = null;

/** The story of this app start. */
function currentStory(): number {
  picked ??= pickStory();
  return picked;
}

const never = () => () => {};

// Pale tones and nearly the width of the ink: the construction is quiet, but it is really there.
const CIRCLE_TONE = 0.24;
const PALE_TONE = 0.32;
const GUIDE_WIDTH = 2;
// The inner lines of an animal are much thinner than its outline, so its shape reads first.
const INK_WIDTH = 2.2;
const FINE_WIDTH = 1.05;

const FILL: Record<NonNullable<PartFill>, string> = {
  ground: "var(--evolution-ground, var(--splash-ground))",
  ink: "currentColor",
};

const NON_SCALING = { vectorEffect: "non-scaling-stroke" } as const;

const REDUCED_MOTION = "(prefers-reduced-motion: reduce)";

function subscribeReducedMotion(onChange: () => void) {
  const query = window.matchMedia(REDUCED_MOTION);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

/**
 * Whether the user asked for reduced motion. The server cannot know, so server
 * markup hydrates as "no" and then corrects itself; a first render that differs
 * from the server markup is a hydration error.
 */
function useReducedMotion(): boolean {
  return useSyncExternalStore(
    subscribeReducedMotion,
    () => window.matchMedia(REDUCED_MOTION).matches,
    () => false,
  );
}

function paint(el: SVGPathElement, part: FramePart | undefined) {
  if (!part) {
    el.setAttribute("d", "");
    return;
  }
  el.setAttribute("d", part.d);
  el.setAttribute("fill", part.fill ? FILL[part.fill] : "none");
  el.setAttribute("opacity", part.opacity === 1 ? "1" : part.opacity.toFixed(3));
  const width = String(part.fine ? FINE_WIDTH : INK_WIDTH);
  if (el.getAttribute("stroke-width") !== width) el.setAttribute("stroke-width", width);
}

/**
 * The evolution of the animals on the line to us, drawn as line figures that flow from one into
 * the next. On its own it runs through all ten, from Haikouichthys to a spear-holding human (the
 * optimization submit splash), and each is constructed like a figure in a drawing book: its
 * joint circles and a pale outline arrive just before its ink does.
 *
 * With `scene` it plays one of the short stories of evolution-stories.ts instead, the next one
 * of a fixed cycle at each app start: two animals that swim or walk through a sea or over
 * land. The second one is constructed in front of the first, which then becomes it. It moves
 * on for as long as it shows. The scene is wider than the figure and fades out at its two sides.
 *
 * With `launch` it plays such a story with all ten animals, in fast motion, for the start of an
 * optimization.
 *
 * Ink follows `currentColor` (defaults to `--splash-ink`); hidden lines are
 * masked with `--evolution-ground`, which defaults to `--splash-ground`, so set
 * it when the figure sits on another surface. Reduced motion shows the human, still.
 * `durationMs` is the length of the run through the ten animals, with `launch` or without a scene.
 * `still` always shows the still human, for server-rendered markup that has to
 * honour reduced motion before hydration can read it. There is one exception: with a scene,
 * a figure that takes over from a story on the screen goes on with that story.
 */
export function EvolutionMorph({
  width = 260,
  className,
  durationMs = EVOLUTION_DURATION_MS,
  still = false,
  scene = false,
  launch = false,
}: {
  width?: number;
  className?: string;
  durationMs?: number;
  still?: boolean;
  scene?: boolean;
  launch?: boolean;
}) {
  const reducedMotion = useReducedMotion();
  const [takenOver] = useState(() =>
    scene && still && playing && performance.now() - playing.seenAt < HANDOVER_MS ? playing : null,
  );
  const animated = !reducedMotion && (!still || takenOver !== null);
  // The server draws no figure, and the browser picks the story when it takes over.
  const ownStory = useSyncExternalStore(
    never,
    () => (scene && animated && !takenOver ? currentStory() : null),
    () => null,
  );
  const index = takenOver?.index ?? ownStory;
  const story = useMemo(() => {
    if (launch) return animated ? getLaunchStory() : null;
    return index === null ? null : buildStory(index);
  }, [launch, animated, index]);
  const pathRefs = useRef<Array<SVGPathElement | null>>([]);
  const worldRef = useRef<SVGGElement | null>(null);
  const seaRef = useRef<SVGGElement | null>(null);
  const landRef = useRef<SVGGElement | null>(null);
  const penRef = useRef<SVGPathElement | null>(null);
  const circlesRef = useRef<SVGPathElement | null>(null);
  const paleRef = useRef<SVGPathElement | null>(null);
  // The id goes into `url(#...)`, where the punctuation of a React id is not safe.
  const maskId = `evolution-scene-${useId().replace(/[^a-zA-Z0-9]/g, "")}`;

  useEffect(() => {
    if (!animated || (scene && !story)) return;
    let frame = 0;
    let start: number | null = takenOver?.startedAt ?? null;
    const lengthMs = story ? story.lengthMs : EVOLUTION_DURATION_MS;
    const endMs = story ? story.endMs : lengthMs;
    // Only a run through the ten animals changes its speed to fit a time.
    const rate = story && !launch ? 1 : lengthMs / durationMs;
    const tick = (now: number) => {
      start ??= now;
      const elapsed = Math.max(0, now - start) * rate;
      const shot = story ? storyShot(story, elapsed) : lineageShot(elapsed);
      if (index !== null) playing = { index, startedAt: start, seenAt: now };
      pathRefs.current.forEach((el, i) => el && paint(el, shot.parts[i]));
      const ahead = `translate(${shot.ahead.toFixed(2)} 0)`;
      for (const el of [circlesRef, paleRef, penRef]) {
        el.current?.setAttribute("transform", ahead);
      }
      circlesRef.current?.setAttribute("d", shot.circles.d);
      circlesRef.current?.setAttribute("opacity", (shot.circles.show * CIRCLE_TONE).toFixed(3));
      paleRef.current?.setAttribute("d", shot.pale.d);
      paleRef.current?.setAttribute("opacity", (shot.pale.show * PALE_TONE).toFixed(3));
      penRef.current?.setAttribute("d", shot.pen);
      if (story) {
        const at = story.camera(elapsed);
        worldRef.current?.setAttribute("opacity", shot.world.toFixed(3));
        landRef.current?.setAttribute("transform", `translate(${at.x} ${at.y})`);
        seaRef.current?.setAttribute(
          "transform",
          `translate(${at.x} ${at.y - story.sea(elapsed)})`,
        );
      }
      if (elapsed < endMs) frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [animated, scene, launch, story, index, takenOver, durationMs]);

  const world = animated ? story : scene || launch ? getHumanStory() : null;
  const worldMs = animated ? 0 : STORY_MS;
  const camera = world?.camera(worldMs);
  const sea = world?.sea(worldMs);
  // The run through the ten animals is prepared only where it plays.
  const played = story?.evolution ?? (animated && !scene && !launch ? getEvolution() : getHuman());
  const maxParts = Math.max(played.maxParts, getHuman().maxParts);
  const initial = animated ? [] : restFrame(getHuman().animals[0]!);
  return (
    <svg
      viewBox={EVOLUTION_VIEWBOX}
      width={width}
      height={(width * 160) / 200}
      className={className}
      style={{ color: "var(--splash-ink)", overflow: "visible" }}
      fill="none"
      role="img"
      aria-label={
        scene
          ? "Animals evolving from one into the next"
          : "A fish evolving step by step into a human"
      }
    >
      {world && camera && sea !== undefined && (
        <>
          <defs>
            <linearGradient
              id={`${maskId}-sides`}
              gradientUnits="userSpaceOnUse"
              x1={-SCENE_MARGIN}
              x2={200 + SCENE_MARGIN}
              y1={0}
              y2={0}
            >
              <stop offset="0" stopColor="#fff" stopOpacity="0" />
              <stop offset="0.16" stopColor="#fff" />
              <stop offset="0.84" stopColor="#fff" />
              <stop offset="1" stopColor="#fff" stopOpacity="0" />
            </linearGradient>
            <linearGradient
              id={`${maskId}-floor`}
              gradientUnits="userSpaceOnUse"
              x1={0}
              x2={0}
              y1={world.groundY + 5}
              y2={world.groundY + 15}
            >
              <stop offset="0" stopColor="#000" stopOpacity="0" />
              <stop offset="1" stopColor="#000" />
            </linearGradient>
            {/* The world ends softly at its sides, and under the ground it stops short of what is below the figure. */}
            <mask
              id={maskId}
              maskUnits="userSpaceOnUse"
              x={-SCENE_MARGIN}
              y={0}
              width={200 + 2 * SCENE_MARGIN}
              height={world.groundY + 15}
            >
              <rect
                x={-SCENE_MARGIN}
                y={0}
                width={200 + 2 * SCENE_MARGIN}
                height={world.groundY + 15}
                fill={`url(#${maskId}-sides)`}
              />
              <rect
                x={-SCENE_MARGIN}
                y={0}
                width={200 + 2 * SCENE_MARGIN}
                height={world.groundY + 15}
                fill={`url(#${maskId}-floor)`}
              />
            </mask>
            {/* The sea left behind lies deeper than the floor of the scene. A soft floor
                turns its tint into a smudge, so the tint ends on a clean line. */}
            <clipPath id={`${maskId}-water`}>
              <rect
                x={-SCENE_MARGIN}
                y={0}
                width={200 + 2 * SCENE_MARGIN}
                height={world.groundY + 5}
              />
            </clipPath>
          </defs>
          <g ref={worldRef} mask={`url(#${maskId})`} opacity={animated ? 0 : undefined}>
            <g clipPath={`url(#${maskId}-water)`}>
              <g
                ref={seaRef}
                transform={`translate(${camera.x} ${camera.y - sea})`}
                stroke="currentColor"
              >
                <path d={world.art.water} fill="currentColor" fillOpacity={0.05} stroke="none" />
                <path d={world.art.surface} strokeWidth={1.2} opacity={0.45} {...NON_SCALING} />
                <path d={world.art.marks} strokeWidth={1.2} opacity={0.2} {...NON_SCALING} />
              </g>
            </g>
            <g ref={landRef} transform={`translate(${camera.x} ${camera.y})`} stroke="currentColor">
              <path d={world.art.land} fill={FILL.ground} stroke="none" />
              <path d={world.art.ticks} strokeWidth={1.2} opacity={0.3} {...NON_SCALING} />
              <path d={world.art.plants} strokeWidth={1.2} opacity={0.4} {...NON_SCALING} />
              <path d={world.art.ground} strokeWidth={1.6} opacity={0.7} {...NON_SCALING} />
            </g>
          </g>
        </>
      )}
      <g>
        {Array.from({ length: maxParts }, (_, i) => {
          const part = initial[i];
          return (
            <path
              key={i}
              ref={(el) => {
                pathRefs.current[i] = el;
              }}
              d={part?.d ?? ""}
              fill={part?.fill ? FILL[part.fill] : "none"}
              stroke="currentColor"
              strokeWidth={part?.fine ? FINE_WIDTH : INK_WIDTH}
              strokeMiterlimit={8}
              vectorEffect="non-scaling-stroke"
            />
          );
        })}
      </g>
      {/* Over the ink, so a filled body does not hide them. On the ink itself they do not show. */}
      {animated && (
        <>
          <path
            ref={circlesRef}
            stroke="currentColor"
            strokeWidth={GUIDE_WIDTH}
            opacity={0}
            {...NON_SCALING}
          />
          <path
            ref={paleRef}
            stroke="currentColor"
            strokeWidth={GUIDE_WIDTH}
            opacity={0}
            {...NON_SCALING}
          />
          <path ref={penRef} stroke="currentColor" strokeWidth={GUIDE_WIDTH} {...NON_SCALING} />
        </>
      )}
    </svg>
  );
}
