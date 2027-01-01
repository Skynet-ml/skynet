/** The pane's file tabs, shared by the pane (artifacts) and the Changes pane (submit). */

import * as React from "react";

/** The window event that puts the text `detail` in the open chat's message box. */
export const ADD_TO_CHAT_EVENT = "skynet:add-to-chat";

/** The window event that puts the caret in the search of the chat's files. */
export const FILE_SEARCH_EVENT = "skynet:file-search";
let searchAsked = false;

/** Ask for the search of the chat's files; a pane that opens for it answers when it shows. */
export function askFileSearch(): void {
  searchAsked = true;
  window.dispatchEvent(new Event(FILE_SEARCH_EVENT));
}

/** Whether the search was asked for; one caller gets the answer. */
export function takeFileSearch(): boolean {
  const asked = searchAsked;
  searchAsked = false;
  return asked;
}

/** What the Changes pane reads and asks of the pane's file tabs. */
export interface FileTabs {
  /** The file whose tab is selected; null while the Changes tab shows. */
  view: string | null;
  /** Counts each ask to show a file, so a new ask for a file that failed to read reads it again. */
  asks: number;
  /** The paths of the open file tabs, in the row's order. */
  open: readonly string[];
  /** Open or focus a file's tab, or the Changes tab for null. A preview tab is replaced by the next preview. */
  show: (path: string | null, preview?: boolean) => void;
  /** Keep a file's preview tab: the user edited the file. */
  keep: (path: string) => void;
  /** Close the tabs of files that left the draft. */
  close: (paths: readonly string[]) => void;
  /** Open the file picker; absent where the pane has none. */
  pick?: () => void;
}

/** The pane gives its file tabs to the Changes pane; null outside a pane. */
export const FileTabsContext = React.createContext<FileTabs | null>(null);

/** True inside an extra Files tab: its Changes pane keeps its own view and does not follow the chat's requests. */
export const DetachedFiles = React.createContext(false);
