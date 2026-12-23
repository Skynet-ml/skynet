/*
 * Draw a red rail beside the output of a failed command in a shell that xterm.js draws.
 * The backend's shell hooks print prompt marks (OSC 6973: `<nonce>;P;<exit>` at the prompt,
 * `<nonce>;C` when a command starts). xterm.js hides them. They tell where a command's
 * output sits in the buffer and how the command ended.
 */

/** OSC number of the prompt marks; must match `core/local/shell_integration.py`. */
export const MARK_OSC = 6973;
/** A failed command's rail covers at most this many output lines, the last ones. */
export const RAIL_LINES = 200;

/** One prompt mark: a command starts (`C`), or the prompt shows with the last exit code (`P`). */
type Mark = { nonce: string; kind: "C" } | { nonce: string; kind: "P"; exit: number };

/**
 * Read the body of one OSC 6973 mark.
 *
 * Args:
 *   data: The text after `6973;`.
 *
 * Returns:
 *   The mark, or null when the text is not a mark.
 */
export function parseMark(data: string): Mark | null {
  const found = /^([0-9a-f]{32});(?:P;(-?\d+)|C)$/.exec(data);
  if (!found) return null;
  const nonce = found[1] ?? "";
  return found[2] === undefined
    ? { nonce, kind: "C" }
    : { nonce, kind: "P", exit: Number(found[2]) };
}

interface MarkerLike {
  readonly line: number;
  readonly isDisposed: boolean;
  dispose(): void;
}

interface DecorationLike {
  onRender(listener: (element: HTMLElement) => void): unknown;
  dispose(): void;
}

/** The parts of an xterm.js Terminal that the tracker uses; tests pass a fake. */
export interface CommandTerm {
  parser: {
    registerOscHandler(ident: number, callback: (data: string) => boolean): { dispose(): void };
  };
  registerMarker(cursorYOffset?: number): MarkerLike | undefined;
  registerDecoration(options: {
    marker: MarkerLike;
    x?: number;
    width?: number;
    height?: number;
    layer?: "bottom" | "top";
  }): DecorationLike | undefined;
  buffer: {
    active: {
      baseY: number;
      cursorY: number;
    };
  };
}

/** The tracker's handle: start over, or stop. */
export interface CommandTracker {
  /** Forget the shell: a new shell sends a new nonce on a clean screen. */
  reset(): void;
  dispose(): void;
}

/**
 * Style one rail element: a 2px red line in the view's left padding.
 *
 * Args:
 *   element: The decoration element xterm.js drew; it sets the width on each draw first.
 */
function railStyle(element: HTMLElement): void {
  element.style.width = "2px";
  element.style.marginLeft = "-8px";
  element.style.background = "var(--danger)";
  element.style.pointerEvents = "none";
}

/**
 * Follow the shell's commands in a terminal.
 *
 * Only the first nonce counts, so a program's output cannot fake a mark.
 *
 * Args:
 *   term: The terminal.
 *
 * Returns:
 *   The tracker.
 */
export function trackCommands(term: CommandTerm): CommandTracker {
  let nonce: string | null = null;
  // Where the running command's output starts; null while no command runs.
  let start: MarkerLike | null = null;
  const rails: DecorationLike[] = [];

  const cursorLine = () => term.buffer.active.baseY + term.buffer.active.cursorY;

  const drawRail = (from: number, to: number) => {
    for (let y = Math.max(from, to - RAIL_LINES); y < to; y++) {
      const marker = term.registerMarker(y - cursorLine());
      if (!marker) continue;
      const rail = term.registerDecoration({ marker, x: 0, width: 1, layer: "top" });
      if (!rail) {
        marker.dispose();
        continue;
      }
      rail.onRender(railStyle);
      rails.push(rail);
    }
  };

  const onMark = (data: string) => {
    const mark = parseMark(data);
    if (!mark) return true;
    nonce ??= mark.nonce;
    if (mark.nonce !== nonce) return true;
    // A prompt with no command before it (the first prompt, Enter on an empty line) has no start.
    if (mark.kind === "P" && mark.exit !== 0 && start && !start.isDisposed) {
      drawRail(start.line, cursorLine());
    }
    start?.dispose();
    start = mark.kind === "C" ? (term.registerMarker(0) ?? null) : null;
    return true;
  };

  const handler = term.parser.registerOscHandler(MARK_OSC, onMark);

  const forget = () => {
    for (const rail of rails.splice(0)) rail.dispose();
    start?.dispose();
    start = null;
    nonce = null;
  };

  return {
    reset: forget,
    dispose() {
      forget();
      handler.dispose();
    },
  };
}
