import * as React from "react";

// How far the area starts behind the exit point (as in Radix), and how far a hand
// may tremble back before the move counts as one away from the submenu.
const BLEED_PX = 5;
// A pointer that rests longer than this on another row wants that row (the time Radix uses).
const REST_MS = 300;

/**
 * Return the `ref` for a submenu's content: while it is open, the pointer can
 * go to it at any speed.
 */
export function useSafeTriangle() {
  // In state, not in a ref callback: Radix attaches its refs again on each
  // render, and a move that is under way must not start again.
  const [content, setContent] = React.useState<HTMLElement | null>(null);
  React.useEffect(() => (content ? guardSubmenu(content) : undefined), [content]);
  return setContent;
}

/**
 * Keep an open submenu while the pointer goes to it across the rows below.
 *
 * Radix has the same safe area, but drops it 300 ms after the pointer leaves
 * the row, so a slow move closes the submenu. This keeps the area for as long
 * as the pointer moves toward the submenu: the parent menu does not see those
 * moves, so no other row takes the focus. Touch and keys are not mouse moves
 * and work as before. Returns the function that ends it.
 */
export function guardSubmenu(content: HTMLElement) {
  const trigger = document.getElementById(content.getAttribute("aria-labelledby") ?? "");
  if (!trigger) return;

  let last: { x: number; y: number } | null = null;
  // Where the pointer left the row; null while it is on the row or gave up.
  let exit: { x: number; y: number } | null = null;
  // The most the pointer came toward the submenu since it left the row.
  let reach = 0;
  let movedAt = 0;

  const isSafe = (event: PointerEvent) => {
    if (!exit) return false;
    const rect = content.getBoundingClientRect();
    const right = content.dataset.side === "right";
    const way = (x: number) => (right ? x - exit!.x : exit!.x - x) + BLEED_PX;
    const gone = way(event.clientX);
    reach = Math.max(reach, gone);
    const share = Math.min(gone / way(right ? rect.left : rect.right), 1);
    return (
      gone >= Math.max(0, reach - BLEED_PX) &&
      event.clientY >= exit.y + (rect.top - exit.y) * share &&
      event.clientY <= exit.y + (rect.bottom - exit.y) * share
    );
  };

  const onPointer = (event: PointerEvent) => {
    if (event.pointerType !== "mouse" || content.dataset.state !== "open") return;
    const target = event.target as Node;
    if (content.contains(target)) {
      exit = null;
      return;
    }
    const leaves =
      event.type === "pointerout" &&
      trigger.contains(target) &&
      !trigger.contains(event.relatedTarget as Node | null);
    if (leaves) {
      // The submenu can open under a pointer at rest, so there may be no earlier move.
      exit = last ?? { x: event.clientX, y: event.clientY };
      reach = 0;
      movedAt = event.timeStamp;
    } else if (trigger.contains(target)) exit = null;
    else if (exit && event.timeStamp - movedAt > REST_MS) exit = null;

    if (isSafe(event)) event.stopPropagation();
    else exit = null;
    // The browser also sends moves for a mouse at rest, when the page below it changes.
    if (event.type === "pointermove" && (event.clientX !== last?.x || event.clientY !== last.y)) {
      last = { x: event.clientX, y: event.clientY };
      movedAt = event.timeStamp;
    }
  };

  // On the window in the capture phase: React listens lower, so it can miss a move.
  const types = ["pointermove", "pointerout"] as const;
  for (const type of types) window.addEventListener(type, onPointer, true);
  return () => {
    for (const type of types) window.removeEventListener(type, onPointer, true);
  };
}
