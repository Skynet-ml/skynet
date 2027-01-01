import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import type { ChatListSettings } from "../settings";

// The settings tab and the Snooze menu show the same choices, so they share one copy.
let current: ChatListSettings | null = null;
let changes: Promise<unknown> = Promise.resolve();
// An answer from before a waiting change must not undo it. The answer of the last one has them all.
let waiting = 0;
const listeners = new Set<() => void>();

function keep(next: ChatListSettings | null): void {
  current = next;
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const read = () => engineCall<ChatListSettings>("organise", "settings");

/** The engine's settings of the chat list. Null while they load, and when they cannot load. */
export function useChatListSettings(on: boolean): {
  settings: ChatListSettings | null;
  failed: boolean;
  change: (patch: Partial<ChatListSettings>) => void;
} {
  const settings = useSyncExternalStore(
    subscribe,
    () => current,
    () => null,
  );
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!on) return;
    // A failed read keeps the last copy. The next use reads again.
    changes = changes
      .then(read)
      .then((next) => {
        if (!waiting) keep(next);
      })
      .then(
        () => setFailed(false),
        () => setFailed(true),
      );
  }, [on]);
  const change = useCallback((patch: Partial<ChatListSettings>) => {
    if (!current) return;
    keep({ ...current, ...patch });
    waiting++;
    // One after the other, so an early answer does not undo a later change.
    changes = changes
      .then(() => engineCall<ChatListSettings>("organise", "changeSettings", patch))
      .catch(() => {
        toast.error(msg("organise_chats_settings.save_failed"));
        return read().catch(() => null);
      })
      .then((next) => {
        waiting--;
        if (next && !waiting) keep(next);
      });
  }, []);
  return { settings, failed, change };
}
