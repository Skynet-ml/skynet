/** The code editors that the desktop app found on this computer. */

export interface EditorList {
  editors: Array<{ id: string; label: string }>;
  /** The editor that a plain "Open in editor" uses; null when the computer has none. */
  chosen: string | null;
}

let known: EditorList | null = null;

/** The last list that arrived; null before the first one. */
export const editorsNow = (): EditorList | null => known;

/** Ask the desktop app for the editors. It stays null in a browser and in an older desktop app. */
export async function loadEditors(): Promise<EditorList | null> {
  known = (await window.skynetDesktop?.listEditors?.().catch(() => null)) ?? known;
  return known;
}
