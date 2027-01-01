import { isPairedBrowser } from "@/shared/lib/runtime-env";

/** One question for a folder of the computer. */
export type FolderQuestion = {
  /** Makes the folder ready, and gives its path. A failure keeps the dialog open. */
  take?: (folder: string) => Promise<string>;
  answer: (path: string | null) => void;
};

let asked: FolderQuestion | null = null;
const listeners = new Set<() => void>();
const set = (next: FolderQuestion | null) => {
  asked = next;
  for (const listener of listeners) listener();
};

/** The open question, for the one dialog that `PageFolderPicker` draws. */
export const folderQuestion = {
  get: () => asked,
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => void listeners.delete(listener);
  },
};

/** Ends the question. An answer that comes after the user closed the dialog, or for an older question, is dropped. */
export function answerFolder(question: FolderQuestion, path: string | null) {
  if (asked !== question) return;
  set(null);
  question.answer(path);
}

/**
 * Lets the user look for a folder in the page: a paired browser has no folder window. Null after a close, and when
 * `signal` ends the question (see `useLiveAnswer`).
 */
export function askPageFolder(signal: AbortSignal, take?: FolderQuestion["take"]): Promise<string | null> {
  if (asked) answerFolder(asked, null);
  return new Promise((answer) => {
    if (signal.aborted) return answer(null);
    const question: FolderQuestion = { take, answer };
    signal.addEventListener("abort", () => answerFolder(question, null), { once: true });
    set(question);
  });
}

/** Whether the user can choose a folder here: in the folder window of the desktop app, or in the page when paired. */
export const canPickFolder = (): boolean => Boolean(window.skynetDesktop?.pickFolder) || isPairedBrowser();
