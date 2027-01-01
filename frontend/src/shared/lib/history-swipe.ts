/**
 * Two fingers on the trackpad of a Mac go back and forward, as in a browser.
 * This file holds the rules of the gesture, with no screen.
 */
export type HistoryDirection = "back" | "forward";

const TRIGGER_PX = 120;
// The first events are often diagonal.
const AXIS_LOCK_PX = 8;
// A vertical scroll drifts to the side, so a swipe must clearly be horizontal once it moved this far.
const HORIZONTAL_RATIO = 2;
const RATIO_FROM_PX = 30;
const MOMENTUM_EVENTS = 5;
const WHEEL_NOTCH = 120;
// These use the wheel themselves, or show a page that scrolls somewhere else.
const OWN_WHEEL = '[role="dialog"], [role="alertdialog"], canvas, [data-own-wheel]';

interface Live {
  /** Each event so far can come from a mouse wheel, which never swipes. */
  notches: boolean;
  x: number;
  y: number;
}
type Gesture =
  | (Live & { kind: "pending"; path: EventTarget[]; pointerY: number })
  | (Live & { kind: "swipe"; direction: HistoryDirection; distance: number; deltas: number[]; pointerY: number })
  | { kind: "ignored" };

export interface SwipeProgress {
  direction: HistoryDirection;
  /** From 0 to 1. At 1 the page changes when the fingers leave. */
  progress: number;
  pointerY: number;
}

interface SwipeHost {
  can: (direction: HistoryDirection) => boolean;
  go: (direction: HistoryDirection) => void;
  /** Null hides the mark. */
  show: (progress: SwipeProgress | null) => void;
  /** The zoom of the window; it changes the size of a wheel notch. */
  zoom: () => number;
}

/** Whether the last moves slow down evenly: the fingers left, and macOS lets the scroll run out. */
export function isMomentum(deltas: readonly number[]): boolean {
  const last = deltas.slice(-MOMENTUM_EVENTS);
  if (last.length < MOMENTUM_EVENTS || last.some((delta) => delta <= 0)) return false;
  const ratios = last.slice(1).map((delta, index) => delta / last[index]!);
  return ratios.every((ratio) => ratio >= 0.7 && ratio < 1) && Math.max(...ratios) - Math.min(...ratios) < 0.1;
}

// Chromium counts a wheel notch as 120, divided by the zoom and cut to a whole number.
function isNotch(event: WheelEvent, zoom: number): boolean {
  const { wheelDeltaX = 0, wheelDeltaY = 0 } = event as WheelEvent & { wheelDeltaX?: number; wheelDeltaY?: number };
  const notch = WHEEL_NOTCH / zoom;
  const moves = [wheelDeltaX, wheelDeltaY];
  return (
    moves.some((delta) => Math.round(delta / notch) !== 0) &&
    moves.every((delta) => Math.abs(delta - Math.round(delta / notch) * notch) < 1.5)
  );
}

function isVertical(x: number, y: number): boolean {
  return x + y >= RATIO_FROM_PX && x <= HORIZONTAL_RATIO * y;
}

/** Whether something under the pointer uses a horizontal scroll itself. */
function usesScroll(path: readonly EventTarget[]): boolean {
  return path.some((node) => {
    if (!(node instanceof Element)) return false;
    if (node.matches(OWN_WHEEL)) return true;
    return node.scrollWidth > node.clientWidth && /^(auto|scroll)$/.test(getComputedStyle(node).overflowX);
  });
}

/** Make the handlers of one page. `begin` and `end` are the fingers that touch and leave the trackpad. */
export function createHistorySwipe(host: SwipeHost) {
  let gesture: Gesture | null = null;

  const ignore = () => {
    if (gesture?.kind === "swipe") host.show(null);
    gesture = { kind: "ignored" };
  };
  const release = () => {
    if (gesture?.kind !== "swipe") return;
    const { direction, distance, notches } = gesture;
    ignore();
    if (!notches && distance >= TRIGGER_PX) host.go(direction);
  };

  return {
    begin() {
      if (gesture?.kind === "ignored") gesture = null;
    },
    end() {
      release();
      gesture = null;
    },
    wheel(event: WheelEvent) {
      if (event.shiftKey) return ignore();
      if (gesture === null) {
        if (event.ctrlKey || event.deltaMode !== 0) return ignore();
        gesture = { kind: "pending", notches: true, x: 0, y: 0, path: event.composedPath(), pointerY: event.clientY };
      }
      if (gesture.kind === "ignored") return;
      const moved = event.deltaX !== 0 || event.deltaY !== 0;
      if (moved && !isNotch(event, host.zoom())) gesture.notches = false;
      if (gesture.kind === "pending") {
        const x = (gesture.x += event.deltaX);
        const y = (gesture.y += event.deltaY);
        if (Math.abs(x) + Math.abs(y) < AXIS_LOCK_PX) return;
        const direction = x < 0 ? "back" : "forward";
        if (
          Math.abs(x) <= Math.abs(y) ||
          isVertical(Math.abs(x), Math.abs(y)) ||
          usesScroll([...gesture.path, ...event.composedPath()]) ||
          !host.can(direction)
        )
          return ignore();
        gesture = {
          kind: "swipe",
          notches: gesture.notches,
          x: Math.abs(x),
          y: Math.abs(y),
          direction,
          distance: Math.abs(x),
          deltas: [],
          pointerY: gesture.pointerY,
        };
      } else {
        if (!moved) return release();
        gesture.x += Math.abs(event.deltaX);
        gesture.y += Math.abs(event.deltaY);
        if (isVertical(gesture.x, gesture.y)) return ignore();
        const delta = gesture.direction === "back" ? -event.deltaX : event.deltaX;
        gesture.deltas = [...gesture.deltas.slice(1 - MOMENTUM_EVENTS), delta];
        if (isMomentum(gesture.deltas)) return release();
        gesture.distance = Math.max(0, gesture.distance + delta);
      }
      if (gesture.notches) return;
      const { direction, distance, pointerY } = gesture;
      host.show({ direction, progress: Math.min(1, distance / TRIGGER_PX), pointerY });
    },
  };
}
