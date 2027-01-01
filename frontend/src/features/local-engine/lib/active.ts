/** Says which chats run on the local chat engine. All callers share one stream of the engine's chat list. */
import { isHostCliModelId } from "@/shared/lib/cli-providers";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { ChatSummary } from "../types";
import { keepEngineWatch } from "./client";

type Listener = (chats: readonly ChatSummary[]) => void;

const listeners = new Set<Listener>();
const endListeners = new Set<() => void>();
let chats: readonly ChatSummary[] | null = null;
let ids: ReadonlySet<string> = new Set();
let stop: (() => void) | null = null;
let closed = false;

/** Whether the engine's chat list has this chat. False until `watchEngineChats` got its first list. */
export function isEngineChat(id: string | null | undefined): boolean {
  return !!id && ids.has(id);
}

/** Whether a turn of this chat goes to the engine. `model` is Skynet's model id, for example `claude-code/opus`. */
export function usesEngine({
  chatId,
  model,
}: {
  chatId: string | null | undefined;
  model: string | null | undefined;
}): boolean {
  return isLocalMode() && (isHostCliModelId(model) || isEngineChat(chatId));
}

/**
 * Calls back with the engine's full chat list now and after each change. Call the result to stop.
 * `onEnd` tells that the engine is off or failed, so no turn runs in it.
 */
export function watchEngineChats(cb: Listener, onEnd?: () => void): () => void {
  if (!isLocalMode()) return () => {};
  // One function given twice must still count as two callers.
  const listener: Listener = (value) => cb(value);
  const ended = () => onEnd?.();
  listeners.add(listener);
  endListeners.add(ended);
  if (chats) listener(chats);
  // The watch ended, so this caller starts a new one.
  if (closed) {
    stop?.();
    stop = null;
    closed = false;
  }
  stop ??= keepEngineWatch<readonly ChatSummary[]>(
    "threads",
    "watch",
    [],
    (value) => {
      closed = false;
      chats = value;
      ids = new Set(value.map((chat) => chat.id));
      for (const each of [...listeners]) each(value);
    },
    (error) => {
      if (error.code !== "disconnected" || error.reason === "off" || error.reason === "failed") closed = true;
      if (error.reason === "off" || error.reason === "failed") for (const each of [...endListeners]) each();
    },
  );
  return () => {
    listeners.delete(listener);
    endListeners.delete(ended);
    if (listeners.size > 0) return;
    stop?.();
    stop = null;
    // The next caller gets a fresh list, not an old one. The ids stay for `isEngineChat`.
    chats = null;
  };
}
