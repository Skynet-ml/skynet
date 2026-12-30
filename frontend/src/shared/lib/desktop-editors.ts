/** The code editors that the desktop app found on this computer. */

import * as React from "react";

export interface EditorList {
  editors: Array<{ id: string; label: string }>;
  /** The editor that a plain "Open in editor" uses; null when the computer has none. */
  chosen: string | null;
}

interface Editors {
  /** The last list that arrived; null before the first one, in a browser and in an older desktop app. */
  list: EditorList | null;
  /** True when the last read failed. A list from before stays. */
  failed: boolean;
}

const NONE: Editors = { list: null, failed: false };
let known = NONE;
const listeners = new Set<() => void>();

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

/** Ask the desktop app for the editors, and tell each open menu and setting. */
export async function loadEditors(): Promise<void> {
  const read = window.skynetDesktop?.listEditors;
  if (!read) return;
  known = await read().then(
    (list) => ({ list, failed: false }),
    () => ({ list: known.list, failed: true }),
  );
  for (const listener of listeners) listener();
}

/** Follow the editors of this computer. Each mount reads them again, so a new editor shows. */
export function useEditors(): Editors {
  React.useEffect(() => void loadEditors(), []);
  return React.useSyncExternalStore(
    subscribe,
    () => known,
    () => NONE,
  );
}

/** Save the default editor and open nothing. False when the desktop app refuses it. */
export async function saveEditor(id: string): Promise<boolean> {
  const saved = await window.skynetDesktop?.chooseEditor?.(id).catch(() => false);
  if (saved) await loadEditors();
  return saved === true;
}

/** The installed editors with the user's last choice first. The others keep their order. */
export function chosenFirst({ editors, chosen }: EditorList): EditorList["editors"] {
  return [...editors].sort((a, b) => Number(b.id === chosen) - Number(a.id === chosen));
}
