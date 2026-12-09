// The live state that a sidebar row shows in its trailing slot.
// "question": the chat waits for the user's answer or approval.
// "working": the run or the chat's turn is in progress (a spinning arc).
// "unread": a chat the user is not on got new content since the user last saw it.
// null: the row shows its usual mark (the status dot or the chat age).
export type SidebarRowStatus = "question" | "working" | "unread" | null;

/** The live facts of one chat row. */
export interface ChatRowFacts {
  /** The chat waits for the user's answer or approval. */
  question: boolean;
  /** A turn of the chat runs or waits in the queue. */
  busy: boolean;
  /** The chat changed after the user last saw it. */
  unread: boolean;
  /** The chat shows in the panel now. */
  active: boolean;
}

/**
 * Pick the one state that a chat row shows: question, then working, then unread.
 *
 * The chat on view never shows unread: the user sees its new content there.
 *
 * Args:
 *   facts: The live facts of the chat row.
 *
 * Returns:
 *   The state to show, or null for the chat age.
 */
export function chatRowStatus({ question, busy, unread, active }: ChatRowFacts): SidebarRowStatus {
  if (question) return "question";
  if (busy) return "working";
  if (unread && !active) return "unread";
  return null;
}

/**
 * Pick the state that an optimization row shows.
 *
 * Args:
 *   active: The run's status is an active one (pending, validating, running).
 *
 * Returns:
 *   "working" for an active run, or null for the plain status dot.
 */
export function optimizationRowStatus(active: boolean): SidebarRowStatus {
  return active ? "working" : null;
}

/** The chats that run a turn and the chats that wait for the user. */
export interface ChatActivityIds {
  busy: ReadonlySet<string>;
  waiting: ReadonlySet<string>;
}

/**
 * Merge this tab's live chat state with the server's state from every tab and device.
 *
 * A live turn in this tab wins for its chat: the server state can be one
 * list read old.
 *
 * Args:
 *   live: The chats this tab streams or that wait in this tab.
 *   server: The chats the last list read reports working or waiting.
 *
 * Returns:
 *   The busy and waiting chats to show.
 */
export function mergeChatActivity(live: ChatActivityIds, server: ChatActivityIds): ChatActivityIds {
  const busy = new Set(live.busy);
  const waiting = new Set(live.waiting);
  for (const id of server.busy) if (!live.waiting.has(id)) busy.add(id);
  for (const id of server.waiting) if (!live.busy.has(id)) waiting.add(id);
  return { busy, waiting };
}
