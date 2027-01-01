import * as React from "react";

/** A key that stays down this long is held to talk, not tapped. */
export const HOLD_MS = 300;

export type DictationKeyMode = "auto" | "toggle" | "hold";

/** True when the end of a key press also ends the take that the press started. */
export const releaseEnds = (mode: DictationKeyMode, heldMs: number): boolean =>
  mode === "hold" || (mode === "auto" && heldMs >= HOLD_MS);

const MODIFIERS = [
  ["ctrlKey", "Control"],
  ["metaKey", "Meta"],
  ["altKey", "Alt"],
  ["shiftKey", "Shift"],
] as const;

/**
 * Follow one press of the dictation shortcut to its end.
 *
 * macOS sends no `keyup` for a letter while Command is down, so the release of a modifier of the
 * shortcut counts too, and so does the loss of the window.
 *
 * Returns:
 *   A function that stops following.
 */
export function followPress(press: KeyboardEvent, onRelease: (heldMs: number) => void): () => void {
  const start = press.timeStamp;
  const { code } = press;
  const modifiers = MODIFIERS.filter(([flag]) => press[flag]).map(([, key]) => key as string);
  const stop = () => {
    window.removeEventListener("keyup", keyUp, { capture: true });
    window.removeEventListener("blur", blur);
  };
  const end = (at: number) => {
    stop();
    onRelease(at - start);
  };
  const keyUp = (event: KeyboardEvent) => {
    if (event.code === code || modifiers.includes(event.key)) end(event.timeStamp);
  };
  const blur = (event: Event) => end(event.timeStamp);
  window.addEventListener("keyup", keyUp, { capture: true });
  window.addEventListener("blur", blur);
  return stop;
}

/**
 * The dictation shortcut as tap, hold, or both.
 *
 * Returns:
 *   The handler for each key press of the shortcut. It ignores the repeats of a held key.
 */
export function useDictationKey({
  mode,
  recording,
  start,
  finish,
  discard,
}: {
  mode: DictationKeyMode;
  recording: boolean;
  start: () => void;
  finish: () => void;
  /** Drops a take whose microphone did not open before the release. */
  discard: () => void;
}): (event: KeyboardEvent) => void {
  const stopRef = React.useRef<(() => void) | null>(null);
  React.useEffect(() => () => stopRef.current?.(), []);
  const release = React.useEffectEvent((heldMs: number) => {
    stopRef.current = null;
    if (!releaseEnds(mode, heldMs)) return;
    if (recording) finish();
    else discard();
  });
  return (event) => {
    if (event.repeat) return;
    if (recording) {
      finish();
      return;
    }
    stopRef.current?.();
    // The mode "toggle" never ends a take at the release, so there is nothing to follow.
    stopRef.current = mode === "toggle" ? null : followPress(event, (heldMs) => release(heldMs));
    start();
  };
}
