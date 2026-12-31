import { useSyncExternalStore } from "react";

/** What another part of the app asks the side chats of `chatId` to do. */
export type SideRequest = { readonly chatId: string } & (
  | { readonly kind: "ask" | "draft"; readonly text: string }
  | { readonly kind: "open"; readonly id: string }
);

// A request waits here until the side chats of its chat are on screen.
let waiting: SideRequest | null = null;
const listeners = new Set<() => void>();

export function requestSideChat(next: SideRequest | null): void {
  waiting = next;
  for (const cb of [...listeners]) cb();
}

/** Send a question in a new side chat of `chatId`. */
export const askSideChat = (chatId: string, text: string) =>
  requestSideChat({ chatId, kind: "ask", text });

/** Put a text in the message box of a new side chat of `chatId`. The user sends it. */
export const draftSideChat = (chatId: string, text: string) =>
  requestSideChat({ chatId, kind: "draft", text });

export function useSideRequest(): SideRequest | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => {
        listeners.delete(cb);
      };
    },
    () => waiting,
    () => null,
  );
}
