/** Both Shift keys, as in T3 Code. */
export const DEFAULT_SHORTCUT = "ShiftLeft+ShiftRight";

interface Keys {
  code: string;
  metaKey: boolean;
  ctrlKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
}

const MODIFIER = /^(Shift|Control|Alt|Meta|OS|Fn|CapsLock)/;

/**
 * The shortcut that these keys make, or null while it is not complete.
 *
 * It needs Command, Control or Option with one more key, so that plain typing
 * never takes a picture. The two Shift keys together are the one exception.
 */
export function shortcutFrom(keys: Keys, held: ReadonlySet<string>): string | null {
  if (held.has("ShiftLeft") && held.has("ShiftRight")) return DEFAULT_SHORTCUT;
  if (!keys.code || MODIFIER.test(keys.code)) return null;
  if (!keys.metaKey && !keys.ctrlKey && !keys.altKey) return null;
  return [
    keys.ctrlKey && "Control",
    keys.altKey && "Alt",
    keys.shiftKey && "Shift",
    keys.metaKey && "Meta",
    keys.code,
  ]
    .filter(Boolean)
    .join("+");
}

const MAC: Record<string, string> = { Control: "⌃", Alt: "⌥", Shift: "⇧", Meta: "⌘" };
const OTHER: Record<string, string> = { Control: "Ctrl", Alt: "Alt", Shift: "Shift", Meta: "Win" };

/** The key caps of a shortcut, in the order that the user presses them. */
export function keyCaps(shortcut: string, mac: boolean): string[] {
  const names = mac ? MAC : OTHER;
  return shortcut
    .split("+")
    .map((key) => names[key.replace(/(Left|Right)$/, "")] ?? key.replace(/^(Key|Digit)/, ""));
}

const CONFIG: Record<string, string> = { Control: "Ctrl", Meta: "Super" };

/** The shortcut as the config files of niri and Hyprland write it, such as "Ctrl+Shift+2". */
export function configKeys(shortcut: string): string {
  return shortcut
    .split("+")
    .map((key) => CONFIG[key] ?? key.replace(/^(Key|Digit)/, ""))
    .join("+");
}
