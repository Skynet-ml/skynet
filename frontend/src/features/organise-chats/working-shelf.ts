/** Whether the chat list folds the chats that work now into one section. The browser keeps the choice. */
import { useSyncExternalStore } from "react";

const SHELF_KEY = "app.sidebar.chats.working_shelf";
const listeners = new Set<() => void>();

function read(): boolean {
  try {
    return window.localStorage.getItem(SHELF_KEY) !== "off";
  } catch {
    return true;
  }
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Another window of the app can change the choice.
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

export function setWorkingShelf(on: boolean): void {
  try {
    window.localStorage.setItem(SHELF_KEY, on ? "on" : "off");
  } catch {
    // A blocked storage keeps the default.
  }
  for (const listener of [...listeners]) listener();
}

/** The user's choice. On by default, as in T3. */
export function useWorkingShelf(): boolean {
  return useSyncExternalStore(subscribe, read, () => true);
}
