/** The rules of the offline game: stages, hits, the restart and the best score. */

import assert from "node:assert/strict";
import test from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { STAGE_LENGTH, canRestart, createRun, flyerHeights, hits, holdDuck, parseBest, pressJump, releaseJump, restart, scoreOf, seededRandom, stageAt, stepRun, type Run } from "./engine.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { buildTroupe } from "./figures.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { STAGES } from "./obstacles.ts";

const { bodies } = buildTroupe();
const started = (seed = 1, best = 0) => {
  const run = createRun(bodies, seededRandom(seed), 640, best);
  pressJump(run);
  return run;
};
const running = () => {
  const run = started();
  releaseJump(run);
  for (let i = 0; run.status !== "running" && i < 1000; i++) stepRun(run);
  return run;
};
const untilOver = (run: Run) => {
  for (let i = 0; run.status !== "over" && i < 20000; i++) stepRun(run);
  assert.equal(run.status, "over");
};

test("each animal has its stage, and the last one stays", () => {
  assert.equal(bodies.length, STAGES.length);
  assert.equal(stageAt(0), 0);
  assert.equal(stageAt(STAGE_LENGTH - 1), 0);
  assert.equal(stageAt(STAGE_LENGTH), 1);
  assert.equal(stageAt(STAGE_LENGTH * 100), STAGES.length - 1);
});

test("a run waits for the first jump, and one without jumps ends at an obstacle", () => {
  const waiting = createRun(bodies, seededRandom(1), 640, 0);
  for (let i = 0; i < 200; i++) stepRun(waiting);
  assert.equal(waiting.status, "idle");
  assert.equal(waiting.distance, 0);

  const run = started();
  untilOver(run);
  assert.ok(hits(run));
});

test("the same seed gives the same run", () => {
  const [a, b] = [started(7), started(7)];
  untilOver(a);
  untilOver(b);
  assert.equal(a.distance, b.distance);
  assert.deepEqual(a.obstacles, b.obstacles);
});

test("every animal passes under a flyer at head height only while it ducks", () => {
  STAGES.forEach((stage, i) => {
    const kind = stage.kinds.find((one) => one.flies);
    if (!kind) return;
    const run = running();
    run.distance = STAGE_LENGTH * i + STAGE_LENGTH / 2;
    const y = flyerHeights(kind, bodies[i]!)[1];
    run.obstacles = [{ kind, x: run.distance - kind.width / 2, y, count: 1, width: kind.width, drift: 0 }];
    run.duck = 1;
    assert.equal(hits(run), false, `stage ${i} ducks`);
    run.duck = 0;
    assert.equal(hits(run), true, `stage ${i} stands`);
  });
});

test("a run records a better score only, and restarts after a pause", () => {
  const run = started();
  untilOver(run);
  const score = scoreOf(run.distance);
  assert.equal(run.best, score);
  assert.equal(run.newBest, true);
  assert.equal(canRestart(run), false);
  for (let i = 0; i < 400; i++) stepRun(run);
  assert.equal(canRestart(run), true);
  restart(run);
  assert.equal(run.distance, 0);
  assert.equal(run.best, score);

  const worse = started(1, score + 1);
  untilOver(worse);
  assert.equal(worse.best, score + 1);
  assert.equal(worse.newBest, false);
});

test("a duck in the air brings the runner down sooner", () => {
  const framesInAir = (duck: boolean) => {
    const run = running();
    pressJump(run);
    for (let i = 0; i < 10; i++) stepRun(run);
    // A held key would jump again at the landing.
    releaseJump(run);
    holdDuck(run, duck);
    let frames = 0;
    for (; run.airborne && frames < 1000; frames++) stepRun(run);
    return frames;
  };
  assert.ok(framesInAir(true) < framesInAir(false));
});

test("a best score from storage is a whole positive number or zero", () => {
  assert.equal(parseBest("312"), 312);
  for (const bad of [null, "", "-4", "1.5", "NaN", "Infinity"]) assert.equal(parseBest(bad), 0);
});
