// /fork and the "Fork from this response" button: start a new chat from a reply in
// this one. The tests map its `@/` imports, so `node --test` loads it.

import type { AgentMessage } from "@/shared/ui/agent/types";

/**
 * The messages of a fork after the reply at `index`, or null when `index` names no reply: a chat
 * forks only from a reply, as in T3.
 */
export function forkSlice(messages: readonly AgentMessage[], index: number): AgentMessage[] | null {
  if (messages[index]?.role !== "assistant") return null;
  return messages.slice(0, index + 1).map(withoutCost);
}

/**
 * A fork's copy of `m` with no cost and no id: the source chat paid for its
 * turns, so the fork's /session starts at zero, and the id names a row of the
 * source chat, not of the fork. The compaction summary stays, because the
 * fork's next turn still needs it.
 */
function withoutCost(m: AgentMessage): AgentMessage {
  const { stats: _stats, sideCents: _sideCents, id: _id, ...rest } = m;
  return rest.compaction ? { ...rest, compaction: { ...rest.compaction, cents: null } } : rest;
}

/**
 * The messages a fork opens with: the server's copy, which has the fork's
 * own message ids, so a send or a /compact names the fork's rows. The
 * client's slice, with no ids, only when the copy did not load.
 */
export function forkOpening(
  slice: AgentMessage[],
  saved: AgentMessage[] | null | undefined,
): AgentMessage[] {
  return saved?.length ? saved : slice;
}

/**
 * The place of a fork's first own user message, after `userTurns` turns from its source; the end
 * of the chat when it has none yet.
 */
export function ownTurnsFrom(
  messages: ReadonlyArray<Pick<AgentMessage, "role">>,
  userTurns: number,
): number {
  let seen = 0;
  const index = messages.findIndex((m) => m.role === "user" && ++seen > userTurns);
  return index < 0 ? messages.length : index;
}
