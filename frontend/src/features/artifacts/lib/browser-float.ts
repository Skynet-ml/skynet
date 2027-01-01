/*
 * What the small window with the agent's page knows of the Browser tab in the side pane: whether
 * a page shows there now, and which page showed there when the user closed the pane.
 */

import { useSyncExternalStore } from "react";

export interface FloatState {
  /** A Browser tab is on screen. */
  pane: boolean;
  /** The page that showed when the pane closed, and its chat. */
  left: { tabId: string; chat: string } | null;
  /** Pages whose small window the user closed. */
  dismissed: ReadonlySet<string>;
  /**
   * The last request of an agent to show each page that needs no small window any more: the user
   * saw the page in the pane or closed its window. Null until the first pages arrive, because a
   * request from before a reload is an old one.
   */
  answered: ReadonlyMap<string, number> | null;
}

interface Asked {
  tabId: string;
  asked?: number;
}

const START: FloatState = { pane: false, left: null, dismissed: new Set(), answered: null };
let state = START;
const listeners = new Set<() => void>();

function change(patch: Partial<FloatState>) {
  state = { ...state, ...patch };
  listeners.forEach((listener) => listener());
}

const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

export const useFloatState = (): FloatState =>
  useSyncExternalStore(subscribe, () => state, () => START);

/** The Browser tab shows this page. The user looks at it again, so its small window may come back. */
export function paneShows(tabId: string | null): void {
  const dismissed = new Set(state.dismissed);
  const again = tabId !== null && dismissed.delete(tabId);
  if (state.pane && !state.left && !again) return;
  change({ pane: true, left: null, ...(again && { dismissed }) });
}

/** The Browser tab left the screen. `left` names its page when the whole pane closed. */
export function paneHides(left: FloatState["left"]): void {
  if (state.pane || left) change({ pane: false, left });
}

/** Whether a Browser tab is on screen now, for code outside React. */
export const paneIsShown = (): boolean => state.pane;

/** The user closed the small window of this page. */
export function dismissFloat(page: Asked): void {
  answerAsked([page]);
  change({ dismissed: new Set(state.dismissed).add(page.tabId), left: null });
}

/** The requests of these pages need no small window any more. */
export function answerAsked(pages: readonly Asked[]): void {
  const answered = new Map(state.answered);
  for (const { tabId, asked } of pages) if (asked !== undefined) answered.set(tabId, asked);
  change({ answered });
}

/** Forgets everything. For tests. */
export const resetFloat = (): void => change(START);
