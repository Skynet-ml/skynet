import type { DraftStorage } from "@/shared/lib/composer-draft-storage";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { byModel } from "../../../shared/ui/agent/model-parts.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { NEW_CHAT_SLOT, recordKey } from "./composer-drafts.ts";

/** Whether the new chat of this owner has a saved draft. */
export const hasNewChatDraft = (owner: string, storage: DraftStorage): boolean =>
  storage.getItem(recordKey(owner, NEW_CHAT_SLOT)) !== null;

/**
 * Make the text of a link the draft of the new chat. The next page load reads it.
 * The user did not write it, so a command or a mention in it does not count as theirs.
 */
export function saveLinkedDraft(owner: string, text: string, storage: DraftStorage): void {
  storage.setItem(
    recordKey(owner, NEW_CHAT_SLOT),
    JSON.stringify({ ...byModel(text), modelTags: [] }),
  );
}
