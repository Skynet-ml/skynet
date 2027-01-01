import type { DraftStorage } from "@/shared/lib/composer-draft-storage";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { byModel } from "../../../shared/ui/agent/model-parts.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { NEW_CHAT_SLOT, chatSlot, recordKey } from "./composer-drafts.ts";

const draftKey = (owner: string, chat: string | null) =>
  recordKey(owner, chat === null ? NEW_CHAT_SLOT : chatSlot(chat));

/** The saved draft as it is stored, to see later whether it changed. Without a chat, the one of the new chat. */
export const storedDraft = (
  owner: string,
  storage: DraftStorage,
  chat: string | null = null,
): string | null => storage.getItem(draftKey(owner, chat));

/** Whether the new chat of this owner has a saved draft. */
export const hasNewChatDraft = (owner: string, storage: DraftStorage): boolean =>
  storedDraft(owner, storage) !== null;

/**
 * Make the text of a link the draft of a chat, or of the new chat. The next page load reads it.
 * The user did not write it, so a command or a mention in it does not count as theirs.
 */
export function saveLinkedDraft(
  owner: string,
  text: string,
  storage: DraftStorage,
  chat: string | null = null,
): void {
  storage.setItem(draftKey(owner, chat), JSON.stringify({ ...byModel(text), modelTags: [] }));
}
