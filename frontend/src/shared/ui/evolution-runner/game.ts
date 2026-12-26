/**
 * The offline game on a page: it draws the run on a canvas, keeps one animation loop, and
 * takes the touches of the screen it is on. The page passes the keys on. No framework, so
 * that the web app and the Mac window share it.
 */

import {
  FIELD_HEIGHT,
  STEP,
  createRun,
  holdDuck,
  morphOf,
  parseBest,
  pressJump,
  releaseJump,
  resizeRun,
  restart,
  scoreOf,
  seededRandom,
  stageAt,
  stepRun,
  type Run,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./engine.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { CLOCK_START, buildTroupe, placeFigure, type Troupe } from "./figures.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { FIGURE, drawPixels } from "./pixel-font.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { GROUND_Y, INK_WIDTH, drawWorld, pathOf, type Paint } from "./scenery.ts";

const BEST_KEY = "skynet.offline-game.best";
const FRAME_MS = 1000 / 60;
// A longer pause between two frames is a stall: the game waits instead of jumping ahead.
const MAX_FRAMES = 6;
/** How far the world goes past the centre of the runner before the first jump. */
const STRIP = 150;
/** Over this length the end of the world fades out. */
const FADE = 90;
/** The world fades over this length at both ends of the field, so that no edge cuts it. */
const EDGE = 28;
/** One pixel of the score, for figures with the share of the field that the browser's own have. */
const FIGURE_PIXEL = 2;
const SCORE_TOP = 6;
const FLASH_HALF = 15;
const SWIPE_DOWN = 22;
const FLYER_BEAT = 9;
/** Scales, ribs and fur, on the screen: thin and pale enough not to fill in at this size. */
const FINE_WIDTH = 0.5;
const FINE_ALPHA = 0.7;

export type GameState = {
  status: "idle" | "running" | "over";
  score: number;
  best: number;
  newBest: boolean;
  night: boolean;
};

export type Game = {
  keyDown: (event: KeyboardEvent) => void;
  keyUp: (event: KeyboardEvent) => void;
  restart: () => void;
  /** Read the colours again after a change of theme. */
  repaint: () => void;
  destroy: () => void;
  /** The live run, for a scripted player. */
  run: Run;
};

function readBest(): number {
  try {
    return parseBest(localStorage.getItem(BEST_KEY));
  } catch {
    return 0;
  }
}

function writeBest(best: number): void {
  try {
    localStorage.setItem(BEST_KEY, String(best));
  } catch {
    // Storage can be off; the best score then lasts as long as the page.
  }
}

let troupe: Troupe | null = null;

const digits = (score: number) => String(score).padStart(5, "0");

function drawScore(ctx: CanvasRenderingContext2D, paint: Paint, run: Run, ratio: number): void {
  const lit = run.flash > 0 && run.status === "running";
  // During a flash the score holds the hundred it celebrates, and blinks.
  const score = lit ? Math.floor(scoreOf(run.distance) / 100) * 100 : scoreOf(run.distance);
  const size = Math.max(1, Math.round(FIGURE_PIXEL * ratio));
  const step = FIGURE * size;
  const top = Math.round(SCORE_TOP * ratio);
  const left = ctx.canvas.width - 5 * step + size;
  ctx.save();
  ctx.resetTransform();
  if (!lit || Math.floor(run.flash / FLASH_HALF) % 2 === 0) {
    ctx.fillStyle = lit ? paint.accent : paint.ink;
    drawPixels(ctx, digits(score), left, top, size);
  }
  if (run.best > 0) {
    ctx.fillStyle = paint.ink;
    ctx.globalAlpha = 0.62;
    drawPixels(ctx, `HI ${digits(run.best)}`, left - 9 * step, top, size);
  }
  ctx.restore();
}

function drawObstacles(
  ctx: CanvasRenderingContext2D,
  paint: Paint,
  run: Run,
  ground: (x: number) => number,
): void {
  ctx.strokeStyle = paint.ink;
  for (const { kind, x, y, count } of run.obstacles) {
    const beat = Math.floor((run.distance / run.speed + x) / FLYER_BEAT) % kind.frames.length;
    const art = kind.frames[Math.abs(beat)]!;
    for (let i = 0; i < count; i++) {
      const at = x - run.distance + run.runnerX + i * kind.width;
      if (at > run.width || at < -kind.width) continue;
      ctx.save();
      ctx.translate(at, ground(at + kind.width / 2) - y);
      ctx.fillStyle = paint.ground;
      for (const solid of art.solids) {
        ctx.fill(pathOf(solid));
        ctx.stroke(pathOf(solid));
      }
      if (art.lines) ctx.stroke(pathOf(art.lines));
      ctx.fillStyle = paint.ink;
      if (art.dots) ctx.fill(pathOf(art.dots));
      ctx.restore();
    }
  }
}

function drawRunner(
  ctx: CanvasRenderingContext2D,
  paint: Paint,
  run: Run,
  cast: Troupe,
  clock: number,
): void {
  const stage = stageAt(run.distance);
  const t = morphOf(run);
  const morph = (1 - Math.cos(Math.PI * t)) / 2;
  const { matrix, scale } = placeFigure(cast, stage, morph, run.duck);
  ctx.save();
  ctx.translate(run.runnerX, GROUND_Y - run.height);
  ctx.transform(...matrix);
  ctx.strokeStyle = paint.ink;
  for (const part of cast.frame(stage, morph, clock, run.duck > 0.3)) {
    const path = new Path2D(part.d);
    ctx.lineWidth = (part.fine ? FINE_WIDTH : INK_WIDTH) / scale;
    ctx.globalAlpha = Math.max(0, Math.min(1, part.opacity)) * (part.fine ? FINE_ALPHA : 1);
    if (part.fill) {
      ctx.fillStyle = part.fill === "ink" ? paint.ink : paint.ground;
      ctx.fill(path);
    }
    ctx.stroke(path);
  }
  ctx.restore();
}

/** Fade the world out from one place to another, and leave nothing past it. */
function fadeWorld(ctx: CanvasRenderingContext2D, from: number, to: number, width: number): void {
  const fade = ctx.createLinearGradient(from, 0, to, 0);
  for (const u of [0, 0.25, 0.5, 0.75, 1]) fade.addColorStop(u, `rgb(0 0 0 / ${u * u * (3 - 2 * u)})`);
  ctx.save();
  ctx.globalCompositeOperation = "destination-out";
  ctx.fillStyle = fade;
  ctx.fillRect(0, 0, width, FIELD_HEIGHT);
  ctx.restore();
}

/** Three short strokes where the run ended. */
function drawBump(ctx: CanvasRenderingContext2D, paint: Paint, run: Run, cast: Troupe): void {
  const { stand } = cast.bodies[stageAt(run.distance)]!;
  const front = Math.max(...stand.map(([x, , w]) => x + w));
  const top = Math.max(...stand.map(([, b, , h]) => b + h));
  const cruise = cast.bodies[stageAt(run.distance)]!.cruise;
  const pop = Math.min(1, run.over / 7);
  const reach = 1 - (1 - pop) ** 3;
  ctx.strokeStyle = paint.accent;
  ctx.lineWidth = 2;
  const x = run.runnerX + front;
  const y = GROUND_Y - run.height - cruise - top * (1 - 0.4 * run.duck);
  ctx.beginPath();
  for (const angle of [-1.9, -1.2, -0.5]) {
    ctx.moveTo(x + 6 * Math.cos(angle), y + 6 * Math.sin(angle));
    ctx.lineTo(x + (6 + 8 * reach) * Math.cos(angle), y + (6 + 8 * reach) * Math.sin(angle));
  }
  ctx.stroke();
}

/**
 * Start the game on a canvas. `screen` is the element that takes the touches and gives the
 * colours: `--splash-ink`, `--splash-ground` and `--primary`.
 */
export function startGame(
  screen: HTMLElement,
  canvas: HTMLCanvasElement,
  onChange: (state: GameState) => void,
  seed = Date.now(),
): Game {
  const cast = (troupe ??= buildTroupe());
  const ctx = canvas.getContext("2d")!;
  const run = createRun(cast.bodies, seededRandom(seed), canvas.clientWidth, readBest());
  let paint: Paint;
  let clock = CLOCK_START;
  let ambient = 0;
  let frame = 0;
  let last = 0;
  let owed = 0;
  let shown = "";

  const readPaint = () => {
    // A probe turns any colour notation, also a variable of a variable, into one the canvas takes.
    const probe = document.createElement("span");
    screen.append(probe);
    const colour = (name: string) => {
      probe.style.color = `var(${name})`;
      return getComputedStyle(probe).color;
    };
    const ink = colour("--splash-ink");
    const ground = colour("--splash-ground");
    const accent = colour("--primary");
    probe.remove();
    ctx.fillStyle = ink;
    ctx.fillRect(0, 0, 1, 1);
    const dark = ctx.getImageData(0, 0, 1, 1).data[0]! > 128;
    paint = { ink, ground, accent, dark };
  };

  const draw = () => {
    const ratio = canvas.width / canvas.clientWidth || 1;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, run.width, FIELD_HEIGHT);
    // The sharp corners of the animals' own drawing.
    ctx.miterLimit = 8;
    const starry = paint.dark !== run.night > 0;
    const ground = drawWorld(ctx, paint, run.distance, run.runnerX, run.width, ambient, starry);
    drawObstacles(ctx, paint, run, ground);
    if (run.reveal < 1) {
      // Before the first jump only the world round the runner shows.
      const strip = run.runnerX + STRIP;
      const end = strip + (run.width + FADE - strip) * (1 - (1 - run.reveal) ** 3);
      fadeWorld(ctx, end - FADE, end, run.width);
    }
    fadeWorld(ctx, EDGE, 0, run.width);
    fadeWorld(ctx, run.width - EDGE, run.width, run.width);
    if (run.reveal === 1 || run.best > 0) drawScore(ctx, paint, run, ratio);
    drawRunner(ctx, paint, run, cast, clock);
    if (run.status === "over") drawBump(ctx, paint, run, cast);
  };

  const tell = () => {
    const status = run.status === "intro" ? "running" : run.status;
    const night = run.night > 0;
    const key = `${status} ${night}`;
    if (key === shown) return;
    if (status === "over" && run.newBest) writeBest(run.best);
    shown = key;
    onChange({
      status,
      score: scoreOf(run.distance),
      best: run.best,
      newBest: run.newBest,
      night,
    });
  };

  const tick = (now: number) => {
    const frames = Math.min(MAX_FRAMES, (now - last) / FRAME_MS);
    last = now;
    owed += frames;
    while (owed >= STEP) {
      stepRun(run);
      owed -= STEP;
    }
    if (run.status !== "over") {
      ambient += frames;
      // Legs keep pace with the ground, and hang nearly still in the air.
      const pace = run.status === "running" ? 0.72 + run.speed / 22 : 0.5;
      clock += frames * FRAME_MS * pace * (run.airborne && !cast.bodies[stageAt(run.distance)]!.swims ? 0.25 : 1);
    }
    draw();
    tell();
    // After the restart delay nothing moves until the next press.
    frame = run.status === "over" && run.over > 90 ? 0 : requestAnimationFrame(tick);
  };
  const play = () => {
    if (frame || document.hidden) return;
    last = performance.now();
    frame = requestAnimationFrame(tick);
  };
  const pause = () => {
    cancelAnimationFrame(frame);
    frame = 0;
    releaseJump(run);
    holdDuck(run, false);
  };
  const onVisibility = () => (document.hidden ? pause() : play());

  const act = (action: (run: Run) => void) => {
    const over = run.status === "over";
    action(run);
    // The restart button goes away with the focus on it.
    if (over && run.status !== "over") screen.focus();
    play();
  };
  const press = () => act(pressJump);
  const again = () => act(restart);

  const keyDown = (event: KeyboardEvent) => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const onButton = event.target instanceof Element && event.target.closest("button, a") !== null;
    if (event.code === "Space" || event.code === "Enter") {
      if (onButton) return;
      event.preventDefault();
      if (event.code === "Space" && !event.repeat) press();
      else if (event.code === "Enter" && !event.repeat) {
        if (run.status === "over") again();
        else if (run.status === "idle") press();
      }
    } else if (event.code === "ArrowUp") {
      event.preventDefault();
      if (!event.repeat) press();
    } else if (event.code === "ArrowDown") {
      event.preventDefault();
      holdDuck(run, true);
    }
  };
  const keyUp = (event: KeyboardEvent) => {
    if (event.code === "Space" || event.code === "ArrowUp") releaseJump(run);
    if (event.code === "ArrowDown") holdDuck(run, false);
  };

  let touchY = 0;
  let touch = -1;
  const onPointerDown = (event: PointerEvent) => {
    if (event.button !== 0) return;
    if (event.target instanceof Element && event.target.closest("button, a")) return;
    touch = event.pointerId;
    touchY = event.clientY;
    press();
  };
  const onPointerMove = (event: PointerEvent) => {
    if (event.pointerId !== touch || run.duckHeld || event.clientY - touchY < SWIPE_DOWN) return;
    releaseJump(run);
    holdDuck(run, true);
  };
  const onPointerUp = (event: PointerEvent) => {
    if (event.pointerId !== touch) return;
    touch = -1;
    releaseJump(run);
    holdDuck(run, false);
  };

  const resize = () => {
    const css = canvas.clientWidth;
    if (!css) return;
    const ratio = window.devicePixelRatio || 1;
    canvas.style.height = `${FIELD_HEIGHT}px`;
    canvas.width = Math.round(css * ratio);
    canvas.height = Math.round(FIELD_HEIGHT * ratio);
    resizeRun(run, css);
    draw();
  };

  readPaint();
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  resize();
  // A move to another screen changes the size of a pixel, not the width.
  window.addEventListener("resize", resize);
  window.addEventListener("blur", pause);
  window.addEventListener("focus", play);
  document.addEventListener("visibilitychange", onVisibility);
  screen.addEventListener("pointerdown", onPointerDown);
  screen.addEventListener("pointermove", onPointerMove);
  screen.addEventListener("pointerup", onPointerUp);
  screen.addEventListener("pointercancel", onPointerUp);
  play();

  return {
    run,
    keyDown,
    keyUp,
    restart: again,
    repaint: () => {
      readPaint();
      draw();
    },
    destroy: () => {
      pause();
      observer.disconnect();
      window.removeEventListener("resize", resize);
      window.removeEventListener("blur", pause);
      window.removeEventListener("focus", play);
      document.removeEventListener("visibilitychange", onVisibility);
      screen.removeEventListener("pointerdown", onPointerDown);
      screen.removeEventListener("pointermove", onPointerMove);
      screen.removeEventListener("pointerup", onPointerUp);
      screen.removeEventListener("pointercancel", onPointerUp);
    },
  };
}
