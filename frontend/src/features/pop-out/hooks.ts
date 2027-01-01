import { useSyncExternalStore } from "react";

import { awayChat, onPopOuts, popOutBridge, poppedOutChats } from "./bridge";

const NONE: readonly string[] = [];

/** The chat of this small window; null in the main window and on the server. */
export function useOwnPopOutChat(): string | null {
  return useSyncExternalStore(
    () => () => {},
    () => popOutBridge()?.chat ?? null,
    () => null,
  );
}

/** The chats that have their own window now. */
export function usePoppedOutChats(): readonly string[] {
  return useSyncExternalStore(onPopOuts, poppedOutChats, () => NONE);
}

/** The chat whose place in the main window shows the notice; null when a chat shows. */
export function useAwayChat(): string | null {
  return useSyncExternalStore(onPopOuts, awayChat, () => null);
}
