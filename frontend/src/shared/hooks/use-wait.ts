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
  /** Which item it waits for (a file, a chat, a request number). Another one starts the wait again. */
  subject?: string | number | null;
  /** When the work began (`Date.now()`), if it can begin before this view opens. */
  startedAt?: number | null;
  /** The wait ended without a result: its duration says nothing about the next one. */
  failed?: boolean;
  /**
   * The amount of work (bytes, seconds of audio). Pass null while a sized wait does not know
   * its size: it then learns apart, because a time per unit and a whole time do not mix.
   */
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

function historyKey(key: string, size: number | null | undefined): string {
  return size === null ? `${key}:unsized` : key;
}

/** Follow one wait. Null until it is long enough to need a progress line. */
export function useWait({
  key,
  active,
  subject = null,
  startedAt = null,
  failed = false,
  size,
  measured,
  typicalMs,
}: UseWaitOptions): Wait | null {
  const [elapsedMs, setElapsedMs] = useState(0);
  const running = useRef<{ key: string; subject: string | number | null; began: number } | null>(
    null,
  );
  const finish = useEffectEvent(() => {
    const run = running.current;
    running.current = null;
    if (!run || run.key !== key || run.subject !== subject || failed) return;
    const took = performance.now() - run.began;
    if (took >= WAIT_DELAY_MS) rememberWait(historyKey(key, size), took, size ?? undefined);
  });

  useEffect(() => {
    if (!active) {
      finish();
      return;
    }
    const ran = startedAt === null ? 0 : Math.max(0, Date.now() - startedAt);
    const began = performance.now() - ran;
    running.current = { key, subject, began };
    const timer = setInterval(() => setElapsedMs(performance.now() - began), TICK_MS);
    return () => {
      clearInterval(timer);
      setElapsedMs(0);
    };
  }, [active, key, subject, startedAt]);

  if (!active || elapsedMs < WAIT_DELAY_MS) return null;
  if (measured && measured.total > 0) {
    const fraction = Math.min(1, Math.max(0, measured.done / measured.total));
    const ran = measured.elapsedMs ?? elapsedMs;
    const secondsLeft = fraction >= MIN_MEASURED ? (ran * (1 - fraction)) / fraction / 1000 : null;
    return { elapsedMs, fraction, secondsLeft, late: false };
  }
  const expectedMs = expectedWait(historyKey(key, size), size ?? undefined) ?? typicalMs ?? null;
  if (expectedMs === null) return { elapsedMs, fraction: null, secondsLeft: null, late: false };
  const late = elapsedMs >= expectedMs;
  return {
    elapsedMs,
    fraction: estimatedProgress(elapsedMs, expectedMs),
    secondsLeft: late ? null : (expectedMs - elapsedMs) / 1000,
    late,
  };
}
