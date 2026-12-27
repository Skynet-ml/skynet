/** One wrap choice for every code block, kept across reloads, as in Codex. */

import { useSyncExternalStore } from "react";

const WRAP_KEY = "skynet:code-wrap";
const listeners = new Set<() => void>();
let cache: boolean | null = null;

export function readCodeWrap(): boolean {
  if (cache === null) {
    try {
      cache = localStorage.getItem(WRAP_KEY) === "1";
    } catch {
      cache = false;
    }
  }
  return cache;
}

export function setCodeWrap(next: boolean): void {
  cache = next;
  try {
    localStorage.setItem(WRAP_KEY, next ? "1" : "0");
  } catch {
    // Storage is blocked: the setting lasts for this tab only.
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** Whether long code lines wrap; the block's header button and Settings > Code share it. */
export function useCodeWrap(): boolean {
  return useSyncExternalStore(subscribe, readCodeWrap, () => false);
}
