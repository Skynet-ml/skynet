/** How long the undo key takes back the last change of a chat, as in T3 Code. */
const UNDO_MS = 5_000;

let last: { undo: () => void; until: number } | null = null;

/** Let the undo key take back the change that the user made now. */
export function offerUndo(undo: () => void): void {
  last = { undo, until: Date.now() + UNDO_MS };
}

/** What takes back the last change, one time; null when there is none or it is too old. */
export function takeUndo(): (() => void) | null {
  const found = last && Date.now() < last.until ? last.undo : null;
  last = null;
  return found;
}
