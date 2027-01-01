import { useContext, useEffect, useState, useSyncExternalStore } from "react";

import { useVisibleFor } from "@/shared/hooks/use-visible-for";
import { OnPageCover, onPageVisibility, pageHidden } from "@/shared/lib/page-visible";
import { expectedWait, rememberWait } from "@/shared/lib/wait-estimate";

// A ring that the user would see for less than this is not worth showing.
const WORTH_SHOWING_MS = 3000;
// A wait whose forecast was wrong shows its ring after the user saw it for this long.
const WRONG_FORECAST_MS = 5000;
// React's development mode mounts each component twice; the first mount is no wait.
const REAL_WAIT_MS = 50;

const subscribeNever = () => () => {};

/**
 * Forecast one wait when the user first sees it: true when a ring is worth showing. The last
 * waits with this name give the expected time, and time before the user could see it does not
 * count. The wait runs from mount to unmount, and that time is kept for the next forecast.
 */
export function useSpinnerForecast(name: string): boolean {
  const onCover = useContext(OnPageCover);
  const key = `spinner:${name}`;
  const [expectedMs] = useState(() => expectedWait(key));
  // Null until the user can see the wait.
  const [unseenMs, setUnseen] = useState<number | null>(() => (pageHidden(onCover) ? null : 0));
  const wrong = useVisibleFor(WRONG_FORECAST_MS);

  useEffect(() => {
    const began = performance.now();
    const seen = () => {
      if (pageHidden(onCover)) return;
      setUnseen((unseen) => unseen ?? performance.now() - began);
    };
    // A cover can come or go between the first render and this effect.
    queueMicrotask(() => {
      if (pageHidden(onCover)) setUnseen(null);
      else seen();
    });
    const stopWatching = onPageVisibility(seen);
    return () => {
      stopWatching();
      const took = performance.now() - began;
      if (took >= REAL_WAIT_MS) rememberWait(key, took);
    };
  }, [key, onCover]);

  // The server has no history, so the first render in the browser must not use it.
  const hydrated = useSyncExternalStore(
    subscribeNever,
    () => true,
    () => false,
  );
  if (wrong) return true;
  return (
    hydrated &&
    expectedMs !== null &&
    unseenMs !== null &&
    expectedMs - unseenMs >= WORTH_SHOWING_MS
  );
}
