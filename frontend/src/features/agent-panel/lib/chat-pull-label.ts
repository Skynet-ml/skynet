import type { ChatPull } from "@/features/local-engine/types";
import { formatMsg } from "@/shared/lib/messages";
import { pullMark, stateName } from "@/shared/ui/pull-state";

/** What the mark of a chat row says about the pull requests that the chat links to. */
export function chatPullLabel({ number, title, state, others, layers }: ChatPull): string {
  const name = stateName(pullMark(state));
  if (layers && layers > 1) return formatMsg("sidebar.chats.pull_stack", { count: layers, state: name });
  const one = formatMsg("sidebar.chats.pull", { number, state: name }) + (title ? `: ${title}` : "");
  return others ? `${one}, ${formatMsg("sidebar.chats.pull_more", { count: others })}` : one;
}
