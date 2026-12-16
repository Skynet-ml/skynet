import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { finishSteps, loadStepTimes, newTimeline, saveStepTimes, startStep, STARTUP_STEPS } from "../src/main/step-timing";
import { failedStep, formatClock, queuesRecheck, rerunStep, runningView, shortSeconds, stepPhase, type Timeline } from "../src/renderer/timeline";

let dir: string;

beforeEach(() => {
  dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-steps-"));
});

afterEach(() => {
  fs.rmSync(dir, { recursive: true, force: true });
});

describe("step history", () => {
  it("is empty on the first launch and marks it", () => {
    expect(loadStepTimes(dir)).toEqual({});
    const timeline = newTimeline({});
    expect(timeline.firstLaunch).toBe(true);
    expect(timeline.steps.map((s) => s.name)).toEqual([...STARTUP_STEPS]);
    expect(timeline.steps.every((s) => s.estimateMs === undefined)).toBe(true);
  });

  it("ignores a corrupt file and bad values", () => {
    fs.writeFileSync(path.join(dir, "step-times.json"), "{not json");
    expect(loadStepTimes(dir)).toEqual({});
    fs.writeFileSync(path.join(dir, "step-times.json"), JSON.stringify({ postgres: 4000, sandbox: "x", api: -1, web: null }));
    expect(loadStepTimes(dir)).toEqual({ postgres: 4000 });
  });

  it("measures each step and gives the next launch its durations as estimates", () => {
    let timeline = newTimeline({});
    timeline = startStep(timeline, "secrets", 1_000);
    timeline = startStep(timeline, "postgres", 1_200);
    expect(timeline.steps.find((s) => s.name === "secrets")?.durationMs).toBe(200);
    timeline = startStep(timeline, "sandbox", 5_200);
    timeline = finishSteps(timeline, 225_200);
    saveStepTimes(dir, timeline);

    const next = newTimeline(loadStepTimes(dir));
    expect(next.firstLaunch).toBe(false);
    const estimate = (name: string) => next.steps.find((s) => s.name === name)?.estimateMs;
    expect(estimate("secrets")).toBe(200);
    expect(estimate("postgres")).toBe(4_000);
    expect(estimate("sandbox")).toBe(220_000);
    // A step that did not run in the last launch has no estimate.
    expect(estimate("runtime")).toBeUndefined();
  });
});

describe("timeline display", () => {
  // Simulated state: postgres done in 4s, sandbox running against an estimate of 3:40.
  const timeline: Timeline = {
    firstLaunch: false,
    steps: [
      { name: "postgres", startedAt: 0, durationMs: 4_000, estimateMs: 5_000 },
      { name: "sandbox", startedAt: 4_000, estimateMs: 220_000 },
      { name: "python", estimateMs: 48_000 },
    ],
  };

  it("formats a stopwatch clock", () => {
    expect(formatClock(0)).toBe("0:00");
    expect(formatClock(4_900)).toBe("0:04");
    expect(formatClock(72_000)).toBe("1:12");
    expect(formatClock(3_725_000)).toBe("1:02:05");
    expect(formatClock(-5)).toBe("0:00");
  });

  it("gives short steps tenths of a second", () => {
    expect(shortSeconds(800)).toBe("0.8");
    expect(shortSeconds(5_500)).toBe("5.5");
    expect(shortSeconds(10_000)).toBeNull();
  });

  it("never shows 10.0s: a time that rounds to 10 s uses the clock", () => {
    expect(shortSeconds(9_949)).toBe("9.9");
    expect(shortSeconds(9_950)).toBeNull();
    expect(shortSeconds(9_951)).toBeNull();
    expect(shortSeconds(9_999)).toBeNull();
    expect(shortSeconds(10_000)).toBeNull();
  });

  it("tells each step's phase", () => {
    expect(timeline.steps.map(stepPhase)).toEqual(["done", "active", "pending"]);
  });
});

describe("running step view", () => {
  const seconds = (n: string) => `${n}s`;

  it("shows the over-estimate note for a step too short for a fill bar", () => {
    expect(runningView(500, 800, seconds)).toEqual({ time: "0:00 / ~0.8s", fill: false, over: false });
    expect(runningView(30_000, 800, seconds)).toEqual({ time: "0:30 / ~0.8s", fill: false, over: true });
  });

  it("keeps the decimal estimate while a sub-second step runs", () => {
    expect(runningView(400, 600, seconds).time).toBe("0:00 / ~0.6s");
  });

  it("fills the bar from 1.5s and uses a clock from 10s", () => {
    expect(runningView(1_000, 1_500, seconds)).toEqual({ time: "0:01 / ~1.5s", fill: true, over: false });
    expect(runningView(150_000, 138_800, seconds)).toEqual({ time: "2:30 / ~2:18", fill: true, over: true });
  });

  it("shows only the clock when there is no estimate", () => {
    expect(runningView(65_000, undefined, seconds)).toEqual({ time: "1:05", fill: false, over: false });
  });
});

describe("failed startup", () => {
  const done = { firstLaunch: false, steps: [{ name: "secrets", durationMs: 5 }, { name: "api", startedAt: 1 }, { name: "frontend" }] };
  const untimed = { firstLaunch: false, steps: STARTUP_STEPS.map((name) => ({ name })) };

  it("stops on the running step", () => {
    expect(failedStep("error", done)).toBe("api");
  });

  it("maps a missing image to the sandbox step", () => {
    expect(failedStep("image_missing", untimed)).toBe("sandbox");
  });

  it("marks no step for a failure before the first step", () => {
    for (const kind of ["error", "runtime_stopped", "macos_too_old"]) expect(failedStep(kind, untimed)).toBeNull();
  });

  it("runs a crashed step again", () => {
    const crashed = rerunStep({ firstLaunch: false, steps: [{ name: "api", startedAt: 1, durationMs: 9 }, { name: "frontend", durationMs: 3 }] }, "api", 42);
    expect(crashed.steps).toEqual([{ name: "api", startedAt: 42 }, { name: "frontend", durationMs: 3 }]);
    expect(failedStep("error", crashed)).toBe("api");
  });

  it("queues a retry only when the busy check no longer starts the stack", () => {
    expect(queuesRecheck("error")).toBe(true);
    expect(queuesRecheck("checking")).toBe(false);
    expect(queuesRecheck("starting")).toBe(false);
  });
});
