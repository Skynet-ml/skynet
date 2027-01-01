import {
  useContext,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";

import { OnPageCover, onPageVisibility, pageHidden } from "@/shared/lib/page-visible";
import { estimatedProgress, expectedWait, rememberWait } from "@/shared/lib/wait-estimate";

// Every wait in the app follows one rule (the loading rules in frontend/AGENTS.md). When the user
// first sees a wait, the last waits with its key forecast the time that is left. A forecast of
// this long or more shows the progress at once. A shorter one, or none, keeps the skeleton. Only
// a forecast that was wrong shows the progress later, after the user saw the wait for this long.
const SLOW_WAIT_MS = 5000;
const TICK_MS = 500;
// React's development mode mounts each component twice; the first mount is no wait.
const REAL_WAIT_MS = 50;
const NO_TIME: Time = { elapsedMs: 0, seenMs: 0, unseenMs: null };

interface Time {
  elapsedMs: number;
  /** How long the user could see the wait. A hidden window or a covered page does not count. */
  seenMs: number;
  /** How long the work ran before the user could first see it, or null before that moment. */
  unseenMs: number | null;
}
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
  /** Start with the skeleton whatever the forecast says. Every chat load sets it. */
  skeletonFirst?: boolean;
  /** The view goes away when its content arrives, so its unmount ends the wait. */
  endsOnUnmount?: boolean;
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

const subscribeNever = () => () => {};

/**
 * Follow one wait. Null means that it is short: the caller shows its skeleton, never a blank
 * place or a ring.
 */
export function useWait({
  key,
  active,
  subject = null,
  startedAt = null,
  failed = false,
  size,
  measured,
  typicalMs,
  skeletonFirst = false,
  endsOnUnmount = false,
}: UseWaitOptions): Wait | null {
  const [{ elapsedMs, seenMs, unseenMs }, setTime] = useState(NO_TIME);
  const onCover = useContext(OnPageCover);
  const running = useRef<{ key: string; subject: string | number | null; began: number } | null>(
    null,
  );
  const finish = useEffectEvent(() => {
    const run = running.current;
    running.current = null;
    if (!run || run.key !== key || run.subject !== subject || failed) return;
    const took = performance.now() - run.began;
    // Short times count too, so a wait stops showing at once when its loads get fast.
    rememberWait(historyKey(key, size), took, size ?? undefined);
  });

  const leave = useEffectEvent(() => {
    const run = running.current;
    if (endsOnUnmount && run && performance.now() - run.began >= REAL_WAIT_MS) finish();
  });

  useEffect(() => {
    if (!active) {
      finish();
      return;
    }
    const ran = startedAt === null ? 0 : Math.max(0, Date.now() - startedAt);
    const began = performance.now() - ran;
    running.current = { key, subject, began };
    let last = performance.now();
    let seen = 0;
    let unseen: number | null = null;
    let wasHidden = pageHidden(onCover);
    const tick = () => {
      const now = performance.now();
      const hidden = pageHidden(onCover);
      if (!hidden && !wasHidden) seen += now - last;
      wasHidden = hidden;
      last = now;
      if (!hidden) unseen ??= now - began;
      setTime({ elapsedMs: now - began, seenMs: seen, unseenMs: unseen });
    };
    // The forecast starts when the user can see the wait, not at the next tick.
    if (!wasHidden) {
      unseen = ran;
      queueMicrotask(() => {
        if (running.current?.began === began) tick();
      });
    }
    const stopWatching = onPageVisibility(tick);
    const timer = setInterval(tick, TICK_MS);
    return () => {
      clearInterval(timer);
      stopWatching();
      setTime(NO_TIME);
    };
  }, [active, key, subject, startedAt, onCover]);

  useEffect(() => () => leave(), []);

  // The server has no history, so the first render in the browser must not use it.
  const hydrated = useSyncExternalStore(
    subscribeNever,
    () => true,
    () => false,
  );

  if (!active || !hydrated) return null;
  const expectedMs = expectedWait(historyKey(key, size), size ?? undefined) ?? typicalMs ?? null;
  const slow =
    !skeletonFirst &&
    unseenMs !== null &&
    expectedMs !== null &&
    expectedMs - unseenMs >= SLOW_WAIT_MS;
  if (!slow && seenMs < SLOW_WAIT_MS) return null;
  if (measured && measured.total > 0) {
    const fraction = Math.min(1, Math.max(0, measured.done / measured.total));
    const ran = measured.elapsedMs ?? elapsedMs;
    const secondsLeft = fraction >= MIN_MEASURED ? (ran * (1 - fraction)) / fraction / 1000 : null;
    return { elapsedMs, fraction, secondsLeft, late: false };
  }
  if (expectedMs === null) return { elapsedMs, fraction: null, secondsLeft: null, late: false };
  const late = elapsedMs >= expectedMs;
  return {
    elapsedMs,
    fraction: estimatedProgress(elapsedMs, expectedMs),
    secondsLeft: late ? null : (expectedMs - elapsedMs) / 1000,
    late,
  };
}
