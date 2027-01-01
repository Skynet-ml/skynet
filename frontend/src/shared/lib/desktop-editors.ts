/** The code editors of this computer. The engine finds and opens them; the desktop app does it while the engine is off. */

import * as React from "react";

import { engineCall, EngineError } from "@/features/local-engine";
import { pairedMay } from "@/shared/lib/paired-may";
import { isPairedBrowser } from "@/shared/lib/runtime-env";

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

/**
 * How this page opens an editor, as in T3: the desktop app and a paired browser on the same computer open it there.
 * A paired browser on another computer opens a link over SSH. A phone and every other browser cannot.
 */
function editorRoute(): "desktop" | "engine" | "link" | null {
  if (typeof window === "undefined") return null;
  if (!isPairedBrowser()) return window.skynetDesktop?.openInEditor ? "desktop" : null;
  if (/^(localhost|127(\.\d+){3}|\[::1\])$/.test(window.location.hostname))
    return pairedMay("POST /local/engine/v1/editors/open") ? "engine" : null;
  const { userAgent, maxTouchPoints } = navigator;
  // An iPad says that it is a Mac, but no Mac has a touch screen.
  const phone = /iphone|ipad|ipod|android/i.test(userAgent) || (/macintosh/i.test(userAgent) && maxTouchPoints > 1);
  return !phone && pairedMay("POST /local/engine/v1/editors/link") ? "link" : null;
}

/** Whether this page can open a place in an editor. */
export const canOpenInEditor = () => editorRoute() !== null;

/** A page cannot see the editors of its own computer, so T3 offers VS Code there. */
const LINKED: EditorList = { editors: [{ id: "vscode", label: "VS Code" }], chosen: "vscode" };
const SSH_HINT_SEEN = "skynet:editor-ssh-hint-seen";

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
  const route = editorRoute();
  const read = route === "engine" ? async () => null : window.skynetDesktop?.listEditors;
  if (!read && route !== "link") return;
  const turn = ++lastRead;
  const show = (next: Editors, engine: boolean) => {
    fromEngine = engine;
    known = next;
    for (const listener of listeners) listener();
  };
  if (!read) return show({ list: LINKED, failed: false }, false);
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
 *   False when the path is refused or no editor starts. In a browser on another computer: "no_ssh" when the chat's
 *   computer has no SSH address, and "over_ssh" the first time that a link opens.
 */
export async function openWithEditor(
  folder: string,
  path: string | null,
  line: number | null,
  editor: string | null,
): Promise<boolean | "no_ssh" | "over_ssh"> {
  if (editorRoute() === "link") {
    const url = await engineCall<string | null>("editors", "link", { folder, ...(path !== null && { file: path }) });
    if (!url) return "no_ssh";
    window.location.assign(url);
    if (localStorage.getItem(SSH_HINT_SEEN)) return true;
    localStorage.setItem(SSH_HINT_SEEN, "1");
    return "over_ssh";
  }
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
