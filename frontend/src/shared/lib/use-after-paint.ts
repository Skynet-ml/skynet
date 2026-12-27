import * as React from "react";

// A hidden window draws no frames, so a timer also ends the wait.
const HIDDEN_WAIT_MS = 120;

/**
 * Follow a value one paint later, for a body that is slow to draw.
 *
 * Drive the control that the user clicked with the value itself, and the slow
 * body with this copy. The click then shows at once, and React draws the body
 * as low-priority work after it. A new value cancels a wait that still runs.
 *
 * Args:
 *   value: The current value.
 *
 * Returns:
 *   The value of the last painted step; the first render gives `value` itself.
 */
export function useAfterPaint<T>(value: T): T {
  const [shown, setShown] = React.useState(value);
  React.useEffect(() => {
    let task: ReturnType<typeof setTimeout> | undefined;
    const follow = () => {
      clearTimeout(task);
      clearTimeout(hidden);
      cancelAnimationFrame(frame);
      React.startTransition(() => setShown(() => value));
    };
    // A task that a frame starts runs after that frame is on screen.
    const frame = requestAnimationFrame(() => {
      task = setTimeout(follow);
    });
    const hidden = setTimeout(follow, HIDDEN_WAIT_MS);
    return () => {
      clearTimeout(task);
      clearTimeout(hidden);
      cancelAnimationFrame(frame);
    };
  }, [value]);
  return shown;
}
