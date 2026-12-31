import * as React from "react";

import { useDevicePrefs } from "./device-prefs";

/** The part of the width that the chat has next to the open panel, before the user moves the divider. */
export const CHAT_SHARE = 0.45;
export const PANEL_SHARE_KEY = "skynet.panel-share";
const CHATS_MAX = 200;
/** The entry for every chat, and for a new chat that has no key yet. */
const SHARED = "*";

/** Read the kept widths, newest last. A broken text or number counts as no choice. */
export function readShares(): Map<string, number> {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(PANEL_SHARE_KEY) ?? "[]");
    if (!Array.isArray(saved)) return new Map();
    return new Map(
      saved.filter(
        (entry): entry is [string, number] =>
          Array.isArray(entry) &&
          typeof entry[0] === "string" &&
          typeof entry[1] === "number" &&
          entry[1] > 0 &&
          entry[1] < 1,
      ),
    );
  } catch {
    return new Map();
  }
}

/** Keep one width. The oldest chat goes first when there are too many. */
export function storeShare(key: string, share: number): void {
  const shares = readShares();
  shares.delete(key);
  shares.set(key, share);
  const entries = [...shares];
  const chats = entries.filter(([each]) => each !== SHARED).slice(-CHATS_MAX);
  try {
    window.localStorage.setItem(
      PANEL_SHARE_KEY,
      JSON.stringify([...entries.filter(([each]) => each === SHARED), ...chats]),
    );
  } catch {
    // Without storage the width stays until the page closes.
  }
}

/**
 * The chat's part of the width next to the open panel: one for every chat, or one for each chat.
 * A chat without its own width starts from the shared one.
 *
 * Returns:
 *   The share and its setter. The setter shows the width at once and keeps it.
 */
export function usePanelShare(chatKey: string | null): [number, (share: number) => void] {
  const { samePanelWidth } = useDevicePrefs();
  const key = samePanelWidth || chatKey === null ? SHARED : chatKey;
  const [held, setHeld] = React.useState<ReadonlyMap<string, number>>(new Map());
  React.useEffect(() => setHeld(readShares()), []);
  const set = React.useCallback(
    (share: number) => {
      setHeld((before) => new Map(before).set(key, share));
      storeShare(key, share);
    },
    [key],
  );
  return [held.get(key) ?? held.get(SHARED) ?? CHAT_SHARE, set];
}
