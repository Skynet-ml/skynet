/** Pure timing helpers for the startup timeline (tested in test/step-timing.test.ts). */

/** The startup steps in the order startStack runs them. */
export const STARTUP_STEPS = ["secrets", "runtime", "postgres", "sandbox", "python", "migrations", "api", "frontend"] as const;

export interface TimelineStep {
  name: string;
  startedAt?: number;
  durationMs?: number;
  estimateMs?: number;
}

export interface Timeline {
  steps: TimelineStep[];
  firstLaunch: boolean;
}

export type StepPhase = "done" | "active" | "pending";

export function stepPhase(step: TimelineStep): StepPhase {
  if (step.durationMs !== undefined) return "done";
  return step.startedAt !== undefined ? "active" : "pending";
}

// The step a failure belongs to when the main process stopped before it timed any step.
// The macOS and container runtime checks run before the first step, so they have none.
const UNTIMED_FAILURE_STEPS: Partial<Record<string, string>> = { image_missing: "sandbox" };

/** The step a failed startup stopped on: the first running one, or the one its kind implies. */
export function failedStep(kind: string, timeline: Timeline): string | null {
  const running = timeline.steps.find((step) => stepPhase(step) === "active");
  return running?.name ?? UNTIMED_FAILURE_STEPS[kind] ?? null;
}

/** The timeline with step `name` running again, so a crash shows under that step. */
export function rerunStep(timeline: Timeline, name: string, now: number): Timeline {
  return { ...timeline, steps: timeline.steps.map((s) => (s.name === name ? { name, startedAt: now } : s)) };
}

/** A retry click during a busy check is queued, unless that check still starts the stack and answers it itself. */
export function queuesRecheck(kind: string): boolean {
  return kind !== "checking" && kind !== "starting";
}

/** Elapsed time as m:ss, or h:mm:ss from one hour. Rounds down, like a stopwatch. */
export function formatClock(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

/** Seconds with one decimal for a step under 10s ("0.8"), so short steps do not all read 0:00. Null when it would round to "10.0". */
export function shortSeconds(ms: number): string | null {
  const tenths = Math.round(Math.max(0, ms) / 100);
  return tenths < 100 ? (tenths / 10).toFixed(1) : null;
}

/** A step time: "0.8s" under 10s, else m:ss. `seconds` adds the locale's unit to the number. */
export function stepTime(ms: number, seconds: (n: string) => string): string {
  const short = shortSeconds(ms);
  return short === null ? formatClock(ms) : seconds(short);
}

// An estimate shorter than this would fill the bar before anyone sees it move.
const MIN_BAR_MS = 1500;
// How fast the bar of a step with no estimate slows down.
const UNKNOWN_TAU_MS = 3500;

/**
 * How much of the running step's bar is filled, from 0 to under 1. It reaches
 * 0.9 at the estimate, or eases toward 0.9 without one, and never fills before
 * the step ends.
 */
export function runningFill(elapsed: number, estimate: number | undefined): number {
  const t = Math.max(0, elapsed);
  if (estimate === undefined) return 0.9 * (1 - Math.exp(-t / UNKNOWN_TAU_MS));
  const span = Math.max(estimate, MIN_BAR_MS);
  return t <= span ? (0.9 * t) / span : 0.9 + 0.07 * (1 - Math.exp(-(t - span) / span));
}

/** The running step's clock, e.g. "0:30 / ~0.8s". */
export function runningTime(elapsed: number, estimate: number | undefined, seconds: (n: string) => string): string {
  const clock = formatClock(elapsed);
  return estimate === undefined ? clock : `${clock} / ~${stepTime(estimate, seconds)}`;
}
