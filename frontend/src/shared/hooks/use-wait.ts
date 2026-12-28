import { useEffect, useEffectEvent, useRef, useState } from "react";

import { estimatedProgress, expectedWait, rememberWait } from "@/shared/lib/wait-estimate";

// A shorter wait ends before a progress line helps, so it shows none and teaches nothing.
export const WAIT_DELAY_MS = 1000;
const TICK_MS = 500;
// Below this share the measured rate is too rough for a time.
const MIN_MEASURED = 0.03;

export interface MeasuredProgress {
  done: number;
  total: number;
  /** How long this work runs, when it started before the wait did. */
  elapsedMs?: number;
}

interface UseWaitOptions {
  /** What the wait is for. Waits with the same key take about the same time. */
  key: string;
  active: boolean;
  /** The wait ended without a result: its duration says nothing about the next one. */
  failed?: boolean;
  /** The amount of work (bytes, seconds of audio), when it is known at the start. */
  size?: number | null;
  /** The real progress, when the work reports it. It wins over the estimate. */
  measured?: MeasuredProgress | null;
  /** The expected time before this device has a history. */
  typicalMs?: number;
}

export interface Wait {
  elapsedMs: number;
  /** 0 to 1, or null while nothing says how long the wait takes. */
  fraction: number | null;
  secondsLeft: number | null;
  /** The wait passed its estimate. */
  late: boolean;
}

/** Follow one wait. Null until it is long enough to need a progress line. */
export function useWait({
  key,
  active,
  failed = false,
  size,
  measured,
  typicalMs,
}: UseWaitOptions): Wait | null {
  const [elapsedMs, setElapsedMs] = useState(0);
  const running = useRef<{ key: string; startedAt: number } | null>(null);
  const finish = useEffectEvent(() => {
    const run = running.current;
    running.current = null;
    if (!run || run.key !== key || failed) return;
    const took = performance.now() - run.startedAt;
    if (took >= WAIT_DELAY_MS) rememberWait(key, took, size ?? undefined);
  });

  useEffect(() => {
    if (!active) {
      finish();
      return;
    }
    const startedAt = performance.now();
    running.current = { key, startedAt };
    const timer = setInterval(() => setElapsedMs(performance.now() - startedAt), TICK_MS);
    return () => {
      clearInterval(timer);
      setElapsedMs(0);
    };
  }, [active, key]);

  if (!active || elapsedMs < WAIT_DELAY_MS) return null;
  if (measured && measured.total > 0) {
    const fraction = Math.min(1, Math.max(0, measured.done / measured.total));
    const ran = measured.elapsedMs ?? elapsedMs;
    const secondsLeft = fraction >= MIN_MEASURED ? (ran * (1 - fraction)) / fraction / 1000 : null;
    return { elapsedMs, fraction, secondsLeft, late: false };
  }
  const expectedMs = expectedWait(key, size ?? undefined) ?? typicalMs ?? null;
  if (expectedMs === null) return { elapsedMs, fraction: null, secondsLeft: null, late: false };
  const late = elapsedMs >= expectedMs;
  return {
    elapsedMs,
    fraction: estimatedProgress(elapsedMs, expectedMs),
    secondsLeft: late ? null : (expectedMs - elapsedMs) / 1000,
    late,
  };
}
