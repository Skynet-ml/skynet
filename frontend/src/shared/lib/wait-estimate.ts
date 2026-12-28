// @ts-expect-error TS5097 -- extensionful so node --test resolves the import
import { layoutHint, rememberLayout } from "./layout-hint.ts";

/*
 * How long a wait takes, learned on this device. Each kind of wait has a key and
 * keeps its last few durations. A wait with a known size (bytes, seconds of audio)
 * keeps the time per unit, so a large file gets a longer estimate than a small one.
 */

const HISTORY_SIZE = 5;
// At the expected time the bar shows about 80%; after it, the bar slows down and
// stops short of 100%, so a slow call never shows as done.
const RATE = 1.7;
const CEILING = 0.97;

/** The share to show as done: from 0 to just under 1, and it only grows with time. */
export function estimatedProgress(elapsedMs: number, expectedMs: number): number {
  if (!(elapsedMs > 0) || !(expectedMs > 0)) return 0;
  return Math.min(CEILING, 1 - Math.exp((-RATE * elapsedMs) / expectedMs));
}

function history(key: string): number[] {
  const stored = layoutHint<unknown>(`wait:${key}`);
  if (!Array.isArray(stored)) return [];
  return stored.filter((n): n is number => typeof n === "number" && n > 0);
}

/** Keep how long a finished wait took. `size` is the amount of work, when it is known. */
export function rememberWait(key: string, durationMs: number, size = 1): void {
  if (!(durationMs > 0) || !(size > 0)) return;
  rememberLayout(`wait:${key}`, [...history(key), durationMs / size].slice(-HISTORY_SIZE));
}

/** The expected duration in ms: the middle of the last waits, or null without any. */
export function expectedWait(key: string, size = 1): number | null {
  const past = history(key).sort((a, b) => a - b);
  if (past.length === 0 || !(size > 0)) return null;
  return (past[Math.floor((past.length - 1) / 2)] ?? 0) * size;
}
