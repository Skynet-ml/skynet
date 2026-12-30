/** The desktop app's small chat windows, and which chat the main window shows a notice for. */
import { isLocalMode } from "@/shared/lib/runtime-env";

interface PopOutBridge {
  /** The chat of this window; null in the main window. */
  chat: string | null;
  state: () => Promise<string[] | null>;
  open: (chat: string) => Promise<boolean | null>;
  close: (chat: string) => Promise<void>;
  back: (chat: string) => Promise<boolean | null>;
  go: (path: string) => Promise<boolean | null>;
  onChanged: (listener: (chats: string[]) => void) => () => void;
  onGo: (listener: (path: string) => void) => () => void;
}

/** The small windows of the Mac app; null on the web, in remote mode and in an older desktop app. */
export function popOutBridge(): PopOutBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  return (window as { skynetDesktop?: { popOut?: PopOutBridge } }).skynetDesktop?.popOut ?? null;
}

const listeners = new Set<() => void>();
let poppedOut: readonly string[] = [];
let away: string | null = null;
let stop: (() => void) | null = null;

function notify(): void {
  for (const listener of [...listeners]) listener();
}

function publish(chats: readonly string[]): void {
  poppedOut = chats;
  notify();
}

/** Call back after each change of the windows or of the notice. Call the result to stop. */
export function onPopOuts(listener: () => void): () => void {
  listeners.add(listener);
  const bridge = popOutBridge();
  if (bridge && !stop) {
    let changed = false;
    stop = bridge.onChanged((chats) => {
      changed = true;
      publish(chats);
    });
    // A change that came during the read is newer than the answer.
    bridge.state().then(
      (chats) => {
        if (chats && !changed) publish(chats);
      },
      () => {},
    );
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size > 0) return;
    stop?.();
    stop = null;
  };
}

/** The chats that have their own window now. */
export const poppedOutChats = (): readonly string[] => poppedOut;

/** The chat whose place in the main window shows the notice; null when a chat shows. */
export const awayChat = (): string | null => away;

/** Show the notice for a chat in the main window, or end it with null. */
export function setAwayChat(chat: string | null): void {
  if (away === chat) return;
  away = chat;
  notify();
}

/** Close the window of a chat that the user archived or deleted. The main window does not open it again. */
export function closePopOut(chat: string): void {
  if (away === chat) setAwayChat(null);
  void popOutBridge()
    ?.close(chat)
    .catch(() => {});
}
