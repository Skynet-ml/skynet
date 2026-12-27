import { useEffect, useRef, type RefObject } from "react";

/**
 * Keep the focus on the fullscreen button of a canvas. The canvas moves to another place in the
 * page, so the browser removes the pressed button and drops the focus.
 *
 * Args:
 *   isMaximized: Whether the canvas fills the screen.
 *
 * Returns:
 *   The ref for an element around the button.
 */
export function useFullscreenButtonFocus(isMaximized: boolean): RefObject<HTMLSpanElement | null> {
  const around = useRef<HTMLSpanElement>(null);
  const last = useRef(isMaximized);
  useEffect(() => {
    if (last.current === isMaximized) return;
    last.current = isMaximized;
    const focused = document.activeElement;
    if (focused && focused !== document.body) return;
    around.current?.querySelector("button")?.focus({ preventScroll: true });
  }, [isMaximized]);
  return around;
}
