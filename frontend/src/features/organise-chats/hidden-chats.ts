/** The chats that the user's hidden tags take out of every list. A hidden chat still opens from its link. */
import type { ChatSummary } from "@/features/local-engine/types";
import type { ChatListSettings } from "./settings";

const NONE: ReadonlySet<string> = new Set();

/** The ids to leave out. Empty while the choice is off or not known. */
export function hiddenChatIds(
  known: readonly ChatSummary[],
  settings: Pick<ChatListSettings, "hideTagged" | "hiddenTags"> | null,
): ReadonlySet<string> {
  if (!settings?.hideTagged) return NONE;
  const hidden = new Set((settings.hiddenTags ?? []).map((tag) => tag.trim()).filter(Boolean));
  if (hidden.size === 0) return NONE;
  const byId = new Map(known.map((chat) => [chat.id, chat]));
  // The chat of a subagent follows its parent: only the tags of the top chat count.
  const top = (chat: ChatSummary): ChatSummary => {
    const seen = new Set([chat.id]);
    let at = chat;
    for (;;) {
      const parent = at.parentId ? byId.get(at.parentId) : undefined;
      if (!parent || seen.has(parent.id)) return at;
      seen.add(parent.id);
      at = parent;
    }
  };
  return new Set(
    known.filter((chat) => top(chat).tags?.some((tag) => hidden.has(tag))).map(({ id }) => id),
  );
}
