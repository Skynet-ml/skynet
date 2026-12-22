/**
 * The Chats view's "Group by" buckets for status and environment, in the order the
 * Claude desktop app shows them. This file is import-free so node:test can load it.
 */

/** How the Chats view groups its rows. */
export type ChatGroupBy = "date" | "status" | "folder" | "environment" | "none";

export const CHAT_GROUP_BYS: readonly ChatGroupBy[] = [
  "date",
  "status",
  "folder",
  "environment",
  "none",
];

export type ChatSort = "updatedAt" | "createdAt" | "name" | "manual";
export type ChatFilter = "all" | "unread";
/** How the Chats view shows its list; the browser keeps it between visits. */
export interface ChatView {
  sort: ChatSort;
  filter: ChatFilter;
  groupBy: ChatGroupBy;
}
export const DEFAULT_CHAT_VIEW: ChatView = { sort: "updatedAt", filter: "all", groupBy: "date" };

/**
 * Tell whether the Chats view has nothing for "Reset to defaults" to reset.
 *
 * Args:
 *   view: The Chats view now.
 *   unreadGroups: The keys of the groups that show only unread chats.
 *
 * Returns:
 *   True when the view is the default and no group has its own filter.
 */
export function isDefaultChatView(view: ChatView, unreadGroups: ReadonlySet<string>): boolean {
  return (
    view.groupBy === DEFAULT_CHAT_VIEW.groupBy &&
    view.sort === DEFAULT_CHAT_VIEW.sort &&
    view.filter === DEFAULT_CHAT_VIEW.filter &&
    unreadGroups.size === 0
  );
}

/** A chat's state: it waits for the user, has an unread answer, works, or is done. */
export type ChatStatus = "waiting" | "unread" | "working" | "done";

/** The status groups, top to bottom: the chats that need the user come first. */
export const CHAT_STATUS_ORDER: readonly ChatStatus[] = ["waiting", "unread", "working", "done"];

/** Where a chat runs: on this computer, or on the linked web account. */
export type ChatEnvironment = "local" | "cloud";

export const CHAT_ENVIRONMENT_ORDER: readonly ChatEnvironment[] = ["local", "cloud"];

/** One group of rows with its bucket. */
export interface ChatBucket<K, T> {
  key: K;
  items: T[];
}

/**
 * Give a chat its status bucket.
 *
 * Args:
 *   id: The chat id.
 *   activity: The ids that wait for the user and the ids that work now.
 *   unreadIds: The ids with an answer the user did not read.
 *
 * Returns:
 *   The bucket. A waiting chat is "waiting" also while it works or is unread.
 */
export function chatStatus(
  id: string,
  activity: { waiting: ReadonlySet<string>; busy: ReadonlySet<string> },
  unreadIds: ReadonlySet<string>,
): ChatStatus {
  if (activity.waiting.has(id)) return "waiting";
  if (activity.busy.has(id)) return "working";
  if (unreadIds.has(id)) return "unread";
  return "done";
}

/**
 * Put the rows into buckets in a fixed bucket order.
 *
 * Args:
 *   items: The rows, in the order the list shows them.
 *   order: The buckets, top to bottom.
 *   bucketOf: The row's bucket.
 *
 * Returns:
 *   The buckets that have rows, in `order`. Inside a bucket the rows keep their order.
 */
export function bucketChats<K, T>(
  items: readonly T[],
  order: readonly K[],
  bucketOf: (item: T) => K,
): Array<ChatBucket<K, T>> {
  const buckets = new Map<K, T[]>();
  for (const item of items) {
    const key = bucketOf(item);
    const rows = buckets.get(key) ?? [];
    rows.push(item);
    buckets.set(key, rows);
  }
  return order.flatMap((key) => {
    const rows = buckets.get(key);
    return rows ? [{ key, items: rows }] : [];
  });
}
