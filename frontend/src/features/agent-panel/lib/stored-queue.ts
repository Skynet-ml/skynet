/** The queued messages of each chat, kept in the browser over a reload. A sign-out deletes them with the drafts. */
import type { DraftStorage } from "@/shared/lib/composer-draft-storage";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { partsIn } from "../../../shared/ui/agent/model-parts.ts";
import type { PendingMessage, QueueRecord } from "@/shared/ui/agent/steer-queue";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { chatSlot, recordKey } from "./composer-drafts.ts";

/** Longer queues stay in memory only, so one chat cannot fill the storage. */
const MAX_STORED_CHARS = 500_000;

function readItem(saved: unknown): Array<Omit<PendingMessage, "id">> {
  const { text, modelParts, extra, mode, uncertain, pulling } = (saved ?? {}) as Record<string, unknown>;
  if (typeof text !== "string") return [];
  return [
    {
      text,
      modelParts: partsIn(text, modelParts),
      ...(extra && typeof extra === "object" ? { extra } : {}),
      ...(mode === "plan" || mode === "default" ? { mode } : {}),
      // The page closed while the message was on its way to the shared queue, so it can be there.
      ...(uncertain === true || pulling === true ? { uncertain: true } : {}),
    },
  ];
}

/** The record of one chat's queue. The key ends as the chat's draft key does, so a deleted chat takes both along. */
export function queueRecord(
  owner: string,
  conversationId: string,
  storage: DraftStorage | null,
): QueueRecord {
  const key = recordKey(owner, `queue:${chatSlot(conversationId)}`);
  return {
    key,
    read: () => {
      try {
        const saved: unknown = JSON.parse(storage?.getItem(key) ?? "null");
        return Array.isArray(saved) ? saved.flatMap(readItem) : [];
      } catch {
        return [];
      }
    },
    write: (items) => {
      try {
        // First, so a write that fails leaves no sent message to come back.
        storage?.removeItem(key);
        const text = JSON.stringify(items);
        if (items.length && text.length <= MAX_STORED_CHARS) storage?.setItem(key, text);
      } catch {
        // Full or blocked storage: the queue stays in memory for this page.
      }
    },
  };
}
