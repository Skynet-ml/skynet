import type { MessageKey } from "@/shared/lib/messages";

/** The app's own keys, as `HotkeysCard` lists them for the Mac app. */
const APP_KEYS: Record<string, MessageKey> = {
  "Meta+KeyK": "agent.hotkeys.search",
  "Meta+Enter": "agent.hotkeys.send",
  "Shift+Meta+Enter": "agent.hotkeys.send_now",
  "Alt+Meta+Enter": "agent.hotkeys.send_new",
  "Alt+Shift+Meta+Enter": "agent.hotkeys.send_next",
  "Meta+KeyS": "agent.hotkeys.stash",
  "Shift+Meta+KeyD": "agent.hotkeys.dictate",
  "Shift+Meta+KeyA": "agent.hotkeys.mode",
  "Meta+KeyN": "agent.hotkeys.new_chat",
  "Shift+Meta+KeyO": "agent.hotkeys.new_chat",
  "Shift+Meta+BracketLeft": "agent.hotkeys.previous_chat",
  "Shift+Meta+BracketRight": "agent.hotkeys.next_chat",
  "Shift+Meta+KeyT": "agent.hotkeys.reopen_tab",
  "Shift+Meta+KeyP": "agent.hotkeys.pin_chat",
  "Shift+Meta+KeyU": "agent.hotkeys.unread_chat",
  "Meta+KeyB": "agent.hotkeys.sidebar",
};

/** Keys that every Mac app uses. A global shortcut would take them from all apps. */
const MAC_KEYS =
  /^(Meta\+(Key[ACFHMOPQVWXZ]|Comma|Space|Backquote|Bracket(Left|Right))|Shift\+Meta\+(KeyZ|Digit[3-5])|Control\+Arrow\w+)$/;

/** The text key of the command that already uses these keys, or null. */
export function takenKeys(shortcut: string): MessageKey | null {
  if (Object.hasOwn(APP_KEYS, shortcut)) return APP_KEYS[shortcut]!;
  if (/^Meta\+Digit[1-9]$/.test(shortcut)) return "agent.hotkeys.jump_chat";
  return MAC_KEYS.test(shortcut) ? "snap_shot.macos" : null;
}
