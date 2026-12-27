import {
  clearNotifications,
  listNotifications,
  removeNotification,
  type NotificationItem,
  type NotificationTab,
  type NotificationUnreadCounts,
} from "@/shared/lib/api";

/** One "Clear all" press: what it covered, so an item that comes later is not part of it. */
export interface InboxClear {
  id: string;
  /** The account and the Local/Web side of the inbox. */
  side: string;
  tab: NotificationTab;
  /** The items that were in the list. */
  ids: ReadonlySet<string>;
  /** When the last item of the list came. */
  oldest: string;
  /** The list had more pages, so every item from before `oldest` is part of the clear. */
  older: boolean;
  /** The unread items it covers, while the server still counts them. */
  unread: NotificationUnreadCounts;
  /** The "Mark all read" presses since then. A press that the server refuses leaves the set. */
  reads: Set<{ tab: NotificationTab }>;
}

/** The unread items of a clear that the server still counts: it marks cleared items read too. */
export function stillUnread({ unread, reads }: InboxClear): NotificationUnreadCounts {
  const tabs = [...reads].map((press) => press.tab);
  if (tabs.includes("everything")) return { focused: 0, everything: 0 };
  if (tabs.includes("focused"))
    return { focused: 0, everything: unread.everything - unread.focused };
  return unread;
}

/** Whether the clear covers the item. */
export function inClear(clear: InboxClear, item: NotificationItem): boolean {
  if (clear.tab === "focused" && !item.focused) return false;
  return clear.ids.has(item.id) || (clear.older && item.created_at < clear.oldest);
}

/**
 * Remove the items of a clear on the server.
 *
 * The clear request takes every item that the tab has when it arrives. So it goes
 * out only when the tab has no other item; if it has one, the items go one by one.
 *
 * Args:
 *   clear: The clear.
 *   stands: False once the clear is taken back, for example for another account.
 */
export async function sendClear(clear: InboxClear, stands: () => boolean): Promise<void> {
  const covered: string[] = [];
  let other = false;
  let cursor: string | null = null;
  do {
    const page = await listNotifications(clear.tab, cursor);
    if (!stands()) return;
    for (const item of page.items) {
      if (inClear(clear, item)) covered.push(item.id);
      else other = true;
    }
    cursor = page.next_cursor;
    const last = page.items.at(-1);
    // Only covered items come after this one, and the clear request takes them too.
    if (!other && clear.older && last && last.created_at < clear.oldest) break;
  } while (cursor);
  if (!other) {
    if (covered.length) await clearNotifications(clear.tab);
    return;
  }
  for (const id of covered) {
    if (!stands()) return;
    await removeNotification(id);
  }
}
