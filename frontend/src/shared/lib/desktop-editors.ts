/** The code editors of this computer. The engine finds and opens them; the desktop app does it while the engine is off. */

import * as React from "react";

import { engineCall, EngineError } from "@/features/local-engine";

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

/** True when the engine gave the last list, so it also opens the editor. */
let fromEngine = false;
let lastRead = 0;

/** The engine's editors, or null while it cannot answer. Its file manager is no code editor, and has its own row. */
async function engineEditors(): Promise<EditorList["editors"] | null> {
  try {
    const found = await engineCall<ReadonlyArray<{ id: string; name: string }>>("editors", "list");
    return found.filter(({ id }) => id !== "file-manager").map(({ id, name }) => ({ id, label: name }));
  } catch {
    return null;
  }
}

/** Ask for the editors, and tell each open menu and setting. The desktop app keeps the user's choice. */
export async function loadEditors(): Promise<void> {
  const read = window.skynetDesktop?.listEditors;
  if (!read) return;
  const turn = ++lastRead;
  const show = (next: Editors, engine: boolean) => {
    fromEngine = engine;
    known = next;
    for (const listener of listeners) listener();
  };
  const asked = engineEditors();
  const own = await read().catch(() => null);
  if (turn !== lastRead) return;
  // A slow engine must not hide the editors that the desktop app knows.
  if (own && !known.list) show({ list: own, failed: false }, false);
  const found = await asked;
  if (turn !== lastRead) return;
  const chosen = own?.chosen ?? null;
  const list = found
    ? { editors: found, chosen: found.some(({ id }) => id === chosen) ? chosen : (found[0]?.id ?? null) }
    : own;
  show(list ? { list, failed: false } : { list: known.list, failed: true }, found !== null);
}

/**
 * Open a picked folder, or a file inside it, in an editor.
 *
 * Args:
 *   folder: The picked folder.
 *   path: The file from the folder, or null for the folder itself.
 *   line: The file's line, from 1, or null.
 *   editor: The editor to use and to remember; null uses the remembered one.
 *
 * Returns:
 *   False when the path is refused or no editor starts.
 */
export async function openWithEditor(
  folder: string,
  path: string | null,
  line: number | null,
  editor: string | null,
): Promise<boolean> {
  if (!known.list) await loadEditors();
  const id = editor ?? known.list?.chosen;
  const desktop = window.skynetDesktop;
  const openFromDesktop = async () => (await desktop?.openInEditor?.(folder, path, line, editor)) ?? false;
  if (!fromEngine || !id) return openFromDesktop();
  try {
    await engineCall("editors", "open", {
      folder,
      editor: id,
      ...(path !== null && { file: path }),
      ...(path !== null && line !== null && { line }),
    });
  } catch (error) {
    // The engine stopped after it gave the list. Without a reason only the answer is lost, and the editor can be open.
    if (error instanceof EngineError && error.code === "disconnected" && error.reason) return openFromDesktop();
    throw error;
  }
  // The editor is open. A choice that is not saved must not show as a failure.
  if (editor) await desktop?.chooseEditor?.(editor).catch(() => false);
  return true;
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
