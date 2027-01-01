import type { AgentTheme } from "@/features/local-engine/types";
import {
  parseChatRowLayout,
  storeChatRowLayout,
  type ChatRowItem,
  type ChatRowPlace,
} from "@/shared/lib/chat-row-layout";

/** T3's items that Skynet's chat row has too. T3's `spacer` has no place on the row. */
const ITEMS: Readonly<Record<string, ChatRowItem>> = {
  projectName: "project",
  projectIcon: "project",
  branch: "branch",
  environment: "place",
  time: "time",
  terminals: "terminals",
  subagents: "subagents",
  pullRequest: "pull",
  issues: "issues",
  agents: "agent",
};

/** T3's lines as the text that Skynet keeps: the line with the title is "beside", each other line is "below". */
export function chatRowLayoutOf(rowLayout: AgentTheme["rowLayout"]): string {
  const found: Array<{ id: ChatRowItem; at: ChatRowPlace }> = [];
  for (const line of ["top", "middle", "bottom", "hidden"]) {
    const items = (rowLayout[line] ?? []).map((item) => item.split(":")[0]!);
    const at = line === "hidden" ? "hidden" : items.includes("title") ? "beside" : "below";
    for (const item of items) {
      const id = Object.hasOwn(ITEMS, item) ? ITEMS[item] : undefined;
      // The project has two items in T3. The one that shows comes first, because "hidden" is the last line.
      if (id && !found.some((each) => each.id === id)) found.push({ id, at });
    }
  }
  return storeChatRowLayout(parseChatRowLayout(found.map(({ id, at }) => `${id}:${at}`).join(",")));
}
