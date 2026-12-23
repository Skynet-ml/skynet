/** Build the user message rail's items from the chat's messages. */

import { splitLineComments } from "@/shared/ui/agent/line-comments";
import type { AgentMessage } from "@/shared/ui/agent/types";
import type { RailItem } from "@/shared/ui/agent/user-message-rail";

/**
 * Make one rail item for each user message that the chat shows.
 *
 * Args:
 *   messages: The chat's messages.
 *
 * Returns:
 *   For each user message: its index, its text and first line without the line
 *   comments, and the text of the replies before the next user message.
 */
export function railItemsOf(messages: readonly AgentMessage[]): RailItem[] {
  const items: RailItem[] = [];
  messages.forEach((m, index) => {
    // The transcript drops a hidden user message (an internal request), so it gets no mark.
    if (m.role !== "user" || m.hidden) return;
    const text = splitLineComments(m.content).rest.trim();
    items.push({ index, label: text.split("\n")[0] ?? "", text, reply: "" });
  });
  // A reply belongs to the last shown user message before it; a hidden request between
  // them does not start a new turn on screen.
  let item = -1;
  messages.forEach((m, index) => {
    while (item + 1 < items.length && items[item + 1]!.index <= index) item++;
    const owner = items[item];
    if (!owner || m.role !== "assistant" || m.hidden || !m.content.trim()) return;
    owner.reply = owner.reply ? `${owner.reply}\n\n${m.content.trim()}` : m.content.trim();
  });
  return items;
}
