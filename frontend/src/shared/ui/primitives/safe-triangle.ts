// How far the area starts behind the exit point, so the first small steps stay inside it (as in Radix).
const BLEED_PX = 5;
// A pointer that rests longer than this on another row wants that row (the time Radix uses).
const REST_MS = 300;

/**
 * Keep an open submenu while the pointer goes to it across the rows below.
 *
 * Radix has the same safe area, but drops it 300 ms after the pointer leaves
 * the row, so a slow move closes the submenu. This keeps the area for as long
 * as the pointer moves toward the submenu: the parent menu does not see those
 * moves, so no other row takes the focus. Pass it as the `ref` of a submenu's
 * content. Touch and keys are not mouse moves and work as before.
 */
export function safeTriangleRef(content: HTMLElement | null) {
  const trigger = document.getElementById(content?.getAttribute("aria-labelledby") ?? "");
  if (!content || !trigger) return;

  let last: { x: number; y: number } | null = null;
  // Where the pointer left the row; null while it is on the row or gave up.
  let exit: { x: number; y: number } | null = null;
  let toward = false;
  let movedAt = 0;

  const isSafe = (event: PointerEvent) => {
    const rect = content.getBoundingClientRect();
    const right = content.dataset.side === "right";
    if (last && event.clientX !== last.x) toward = event.clientX > last.x === right;
    if (!exit || !toward) return false;
    const start = exit.x + (right ? -BLEED_PX : BLEED_PX);
    const share = Math.min((event.clientX - start) / ((right ? rect.left : rect.right) - start), 1);
    return (
      share >= 0 &&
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
    if (leaves) exit = last;
    else if (trigger.contains(target)) exit = null;
    else if (exit && event.timeStamp - movedAt > REST_MS) exit = null;

    if (isSafe(event)) event.stopPropagation();
    else exit = null;
    if (event.type === "pointermove") {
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
