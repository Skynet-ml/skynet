import { keysOf } from "@/shared/lib/key-rules";

/** Keys that the system or the text fields need. */
const KEPT = /^mod\+([acvxzqhm,]|shift\+z)$/;

/**
 * The shortcut of a key press: null while the user still holds only modifiers, and false for keys
 * that cannot be a shortcut, such as a letter alone.
 */
export function recordedKeys(event: KeyboardEvent): string | false | null {
  const keys = keysOf(event);
  if (!keys) return null;
  const alone = !/^(mod|meta|ctrl|alt)\+/.test(keys) && !/^(shift\+)?f\d{1,2}$/.test(keys);
  return alone || KEPT.test(keys) ? false : keys;
}
