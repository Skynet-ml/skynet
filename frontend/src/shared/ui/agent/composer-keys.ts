interface EscapeEvent {
  key: string;
  defaultPrevented?: boolean;
  preventDefault: () => void;
}

/**
 * A held key does its action once: the first press closed a menu or picked its row, and the repeats
 * must not stop the turn or send the draft. Repeats that only edit the text go on to the editor.
 */
export function heldKeyActs(
  event: { key: string; repeat?: boolean; shiftKey: boolean; altKey: boolean; ctrlKey: boolean; metaKey: boolean },
  popupOpen: boolean,
): boolean {
  if (!event.repeat) return false;
  if (event.key === "Escape") return true;
  if (event.key === "Tab") return popupOpen;
  if (event.key !== "Enter") return false;
  return popupOpen || event.ctrlKey || event.metaKey;
}

/**
 * Whether the event is Cmd/Ctrl with this Latin letter. A Hebrew or other non-Latin layout gives its
 * own letter in `key`, so there the place of the key on the keyboard counts.
 */
export function isModLetter(
  event: Pick<KeyboardEvent, "key" | "code" | "shiftKey" | "altKey" | "ctrlKey" | "metaKey">,
  letter: string,
  shift: boolean,
): boolean {
  if (event.shiftKey !== shift || event.altKey || event.ctrlKey === event.metaKey) return false;
  return /^[a-z]$/i.test(event.key)
    ? event.key.toLowerCase() === letter
    : event.code === `Key${letter.toUpperCase()}`;
}

/**
 * Whether a window key event is for `control`: the terminal keeps its keys, and a control that is
 * hidden or behind a dialog does nothing.
 */
export function reachesControl(event: KeyboardEvent, control: HTMLElement | null): boolean {
  if (!control || event.defaultPrevented || event.repeat) return false;
  if (event.target instanceof Element && event.target.closest(".xterm")) return false;
  return showsControl(control);
}

/** Whether the user can use `control` now: it is not hidden, and no dialog covers it. */
export const showsControl = (control: HTMLElement): boolean =>
  !control.closest("[aria-hidden='true'], [inert]") && control.checkVisibility?.() !== false;

/**
 * Leave Escape to open pickers, suggestions, and IME before stopping a turn. `stops` is false when
 * the press is not the user's key for it.
 */
export function handleComposerEscape(
  event: EscapeEvent,
  state: { streaming: boolean; popupOpen: boolean; composing: boolean; stops?: boolean },
  stop?: () => void,
): boolean {
  if (!(state.stops ?? event.key === "Escape") || event.defaultPrevented || !state.streaming || state.popupOpen || state.composing || !stop) {
    return false;
  }
  event.preventDefault();
  stop();
  return true;
}
