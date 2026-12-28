"use client";

import * as React from "react";
import { toast } from "react-toastify";

import {
  getNotificationUnreadCount,
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
  removeNotification,
  webPicked,
  type NotificationItem,
  type NotificationTab,
  type NotificationUnreadCounts,
} from "@/shared/lib/api";
import { onLinkChange } from "@/shared/hooks/use-linked-account";
import {
  cancelDelete,
  deleteWithUndo,
  isDeleteHeld,
  useHeldDeletes,
} from "@/shared/ui/undo-delete";
import { RESOURCE_MODE_EVENT } from "@/shared/lib/resource-mode";
import { msg } from "@/shared/lib/messages";

import { appendPage, mergeHead } from "../lib/catalog";
import { inClear, sendClear, stillUnread, type InboxClear, type ReadPress } from "../lib/inbox-clear";

const INBOX_POLL_MS = 30_000;

/**
 * Run `tick` now and every `intervalMs` while `enabled`, pausing while the
 * tab is hidden and catching up the moment it shows again. A new
 * `restartKey` runs it again at once and restarts the interval.
 */
function usePolling(
  tick: () => void,
  intervalMs: number,
  enabled: boolean,
  restartKey?: string,
) {
  const onTick = React.useEffectEvent(tick);
  React.useEffect(() => {
    if (!enabled) return;
    let timer: ReturnType<typeof setInterval> | null = null;
    const start = () => {
      if (timer !== null) return;
      onTick();
      timer = setInterval(() => onTick(), intervalMs);
    };
    const stop = () => {
      if (timer !== null) clearInterval(timer);
      timer = null;
    };
    const onVisibility = () => (document.hidden ? stop() : start());
    if (!document.hidden) start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [enabled, intervalMs, restartKey]);
}

const NO_UNREAD: NotificationUnreadCounts = { focused: 0, everything: 0 };

type InboxStatus = "loading" | "ready" | "error";

export interface Inbox {
  counts: NotificationUnreadCounts;
  items: NotificationItem[];
  status: InboxStatus;
  /** When the first read of this list began. Null while no such read runs. */
  loadingSince: number | null;
  hasMore: boolean;
  loadingMore: boolean;
  /** The next page did not load. `loadMore` tries again. */
  loadMoreFailed: boolean;
  loadMore: () => void;
  retry: () => void;
  markRead: (item: NotificationItem) => void;
  markAllRead: () => void;
  remove: (item: NotificationItem) => void;
  clearAll: (event: React.MouseEvent<HTMLElement>) => void;
}

// Outside the hook, as a page change can mount the bell again in the undo time.
let clears: InboxClear[] = [];
/** The "Mark all read" presses that have no answer yet. */
const waitingReads = new Set<ReadPress>();
/** Start the list and the counts of every mounted inbox over. */
const restarts = new Set<() => void>();
const inboxSide = (account: string) => `${webPicked() ? "web" : "local"}:${account}`;

/**
 * The inbox behind the bell: the unread counts and the selected tab's list.
 * The counts are polled while the user is signed in. The list is read first,
 * when the polled counts change, and on each poll while the panel is open, so
 * the panel opens on a list that is already there. Opening reads it again. A
 * read is applied on screen at once and sent in the background, and rolled
 * back if the server refuses it; a removal too, with a toast.
 */
export function useInbox({
  account,
  enabled,
  open,
  tab,
}: {
  /** The signed-in user; another one starts the inbox over. */
  account: string;
  enabled: boolean;
  open: boolean;
  tab: NotificationTab;
}): Inbox {
  const [accountRevision, setAccountRevision] = React.useState(0);
  const identity = `${tab}:${accountRevision}:${account}`;
  React.useEffect(() => {
    const restart = () => setAccountRevision((n) => n + 1);
    restarts.add(restart);
    return () => void restarts.delete(restart);
  }, []);
  // A link change or a Local/Web switch moves the inbox to another side.
  React.useEffect(() => {
    const bump = () => {
      for (const { id } of clears) cancelDelete(id);
      setAccountRevision((n) => n + 1);
    };
    const unsubscribe = onLinkChange(bump);
    window.addEventListener(RESOURCE_MODE_EVENT, bump);
    return () => {
      unsubscribe();
      window.removeEventListener(RESOURCE_MODE_EVENT, bump);
    };
  }, []);
  const [counts, setCounts] = React.useState<NotificationUnreadCounts>(NO_UNREAD);
  const [items, setItems] = React.useState<NotificationItem[]>([]);
  const [status, setStatus] = React.useState<InboxStatus>("loading");
  // The list that `items` and `status` are of. The render that changes the list still holds the old ones.
  const [listOf, setListOf] = React.useState(identity);
  const [loadingSince, setLoadingSince] = React.useState<number | null>(null);
  const [cursor, setCursor] = React.useState<string | null>(null);
  const [loadingMore, setLoadingMore] = React.useState(false);
  const [loadMoreFailed, setLoadMoreFailed] = React.useState(false);
  // A ref too, so `loadMore` stays the same function when a page fails: a new
  // one makes the list ask again at once, without end while the server is down.
  const loadingMoreNow = React.useRef(false);
  // A response for a tab the user already left must not land on the new one.
  const tabRef = React.useRef(identity);
  React.useLayoutEffect(() => {
    tabRef.current = identity;
  }, [identity]);
  // Older pages are only fetched once the head has set where they start.
  const headLoaded = React.useRef(false);
  // No list read finished yet, or the last one failed: the next poll reads it.
  const headDue = React.useRef(true);
  // List reads are numbered: a slow answer older than the one shown is stale.
  const listReads = React.useRef(0);
  const listShown = React.useRef(0);
  // The last polled server counts, to see a change. Not `counts`: that also
  // holds local reads and removals the server may refuse.
  const listCounts = React.useRef<NotificationUnreadCounts | null>(null);
  // Grows with each read by an open panel: a closed poll from before it is stale.
  const openReads = React.useRef(0);
  // Ids removed on screen but maybe not on the server yet: a poll racing the
  // DELETE must not bring them back.
  const removing = React.useRef(new Set<string>());
  const withoutRemoving = React.useCallback(
    (list: NotificationItem[]) =>
      removing.current.size ? list.filter((item) => !removing.current.has(item.id)) : list,
    [],
  );

  // Items read on screen but maybe not on the server yet, with their read time:
  // a list read racing the POST must not bring the dots back.
  const reading = React.useRef(new Map<string, string>());
  const withReading = React.useCallback(
    (list: NotificationItem[]) =>
      reading.current.size
        ? list.map((item) => {
            const at = item.read_at ? undefined : reading.current.get(item.id);
            return at ? { ...item, read_at: at } : item;
          })
        : list,
    [],
  );
  /** Show `list` as read, send it, and put the dots of `list` back when the server refuses. */
  const sendRead = React.useCallback(
    (list: NotificationItem[], send: () => Promise<unknown>, onRefused?: () => void) => {
      const now = new Date().toISOString();
      const ids = new Set(list.map((item) => item.id));
      for (const id of ids) reading.current.set(id, now);
      setItems((prev) =>
        prev.map((it) => (ids.has(it.id) && !it.read_at ? { ...it, read_at: now } : it)),
      );
      return send()
        .then(
          () => {
            // The first list of another tab is not on screen yet: keep its answer.
            if (!headLoaded.current) return;
            // A list read that started before the save still has the dots: drop
            // it, and let the next poll read the list.
            listShown.current = listReads.current + 1;
            headDue.current = true;
          },
          () => {
            if (tabRef.current === identity) {
              setItems((prev) =>
                prev.map((it) =>
                  ids.has(it.id) && it.read_at === now ? { ...it, read_at: null } : it,
                ),
              );
            }
            onRefused?.();
          },
        )
        .finally(() => {
          for (const id of ids) if (reading.current.get(id) === now) reading.current.delete(id);
        });
    },
    [identity],
  );

  const refreshHead = React.useCallback(() => {
    const requested = identity;
    const read = (listReads.current += 1);
    if (!headLoaded.current) setLoadingSince((since) => since ?? Date.now());
    listNotifications(tab)
      .then((page) => {
        if (tabRef.current !== requested || read < listShown.current) return;
        listShown.current = read;
        const head = withReading(withoutRemoving(page.items));
        setItems((prev) => (headLoaded.current ? mergeHead(prev, head) : head));
        // Once the user scrolled past the first page, keep the deeper cursor.
        if (!headLoaded.current) setCursor(page.next_cursor);
        headLoaded.current = true;
        setLoadingSince(null);
        // A newer read may have failed: only the newest answer ends the retry.
        headDue.current = read !== listReads.current;
        setStatus("ready");
      })
      .catch(() => {
        if (tabRef.current !== requested || read < listShown.current) return;
        headDue.current = true;
        // A failed background poll keeps what is on screen.
        if (!headLoaded.current) {
          setLoadingSince(null);
          setStatus("error");
        }
      });
  }, [tab, identity, withoutRemoving, withReading]);

  const refreshCounts = React.useCallback(() => {
    const requested = identity;
    return getNotificationUnreadCount()
      .then((next) => {
        if (tabRef.current !== requested) return null;
        setCounts(next);
        return next;
      })
      .catch(() => null);
  }, [identity]);

  // Switching tabs starts that list over; the poll below fetches it at once.
  React.useEffect(() => {
    headLoaded.current = false;
    headDue.current = true;
    listCounts.current = null;
    removing.current.clear();
    reading.current.clear();
    setCounts(NO_UNREAD);
    loadingMoreNow.current = false;
    setLoadingMore(false);
    setLoadMoreFailed(false);
    setLoadingSince(null);
    setItems([]);
    setCursor(null);
    setStatus("loading");
    setListOf(identity);
  }, [identity]);

  const refresh = () => {
    if (open) {
      // The user can read or remove items while the panel is open, so the first
      // poll after it closes reads the list whatever the counts say.
      listCounts.current = null;
      openReads.current += 1;
      refreshHead();
      void refreshCounts();
      return;
    }
    const reads = openReads.current;
    // The list goes after the counts: counts newer than the list would hide an
    // item that arrived between the two from every later poll.
    void refreshCounts().then((next) => {
      if (tabRef.current !== identity || openReads.current !== reads) return;
      const known = listCounts.current;
      if (next) listCounts.current = next;
      const changed =
        next && (known?.focused !== next.focused || known.everything !== next.everything);
      if (changed || headDue.current) refreshHead();
    });
  };
  usePolling(refresh, INBOX_POLL_MS, enabled, identity);

  // Opening the panel shows what was prefetched and checks for anything newer.
  const onOpen = React.useEffectEvent(refresh);
  React.useEffect(() => {
    if (enabled && open) onOpen();
  }, [enabled, open]);

  const loadMore = React.useCallback(() => {
    if (!cursor || loadingMoreNow.current) return;
    const requested = identity;
    loadingMoreNow.current = true;
    setLoadingMore(true);
    setLoadMoreFailed(false);
    listNotifications(tab, cursor)
      .then((page) => {
        if (tabRef.current !== requested) return;
        setItems((prev) => appendPage(prev, withReading(withoutRemoving(page.items))));
        setCursor(page.next_cursor);
      })
      .catch(() => {
        if (tabRef.current === requested) setLoadMoreFailed(true);
      })
      .finally(() => {
        if (tabRef.current !== requested) return;
        loadingMoreNow.current = false;
        setLoadingMore(false);
      });
  }, [cursor, tab, identity, withoutRemoving, withReading]);

  const retry = React.useCallback(() => {
    setStatus("loading");
    refreshHead();
  }, [refreshHead]);

  const markRead = React.useCallback((item: NotificationItem) => {
    if (item.read_at) return;
    setCounts((prev) => ({
      focused: item.focused ? Math.max(0, prev.focused - 1) : prev.focused,
      everything: Math.max(0, prev.everything - 1),
    }));
    // No message: the user only opened the item.
    void sendRead([item], () => markNotificationRead(item.id), () => void refreshCounts());
  }, [sendRead, refreshCounts]);

  const markAllRead = React.useCallback((onRefused: () => void) => {
    setCounts((prev) =>
      tab === "everything"
        ? NO_UNREAD
        : { focused: 0, everything: Math.max(0, prev.everything - prev.focused) },
    );
    return sendRead(
      items.filter((item) => !item.read_at),
      () => markAllNotificationsRead(tab),
      () => {
        onRefused();
        toast.error(msg("notifications.read_all_error"));
      },
    ).finally(refreshCounts);
  }, [items, tab, sendRead, refreshCounts]);

  const remove = React.useCallback(
    (item: NotificationItem) => {
      const ids = removing.current;
      if (ids.has(item.id)) return;
      ids.add(item.id);
      setItems((prev) => prev.filter((it) => it.id !== item.id));
      if (!item.read_at) {
        setCounts((prev) => ({
          focused: item.focused ? Math.max(0, prev.focused - 1) : prev.focused,
          everything: Math.max(0, prev.everything - 1),
        }));
      }
      removeNotification(item.id)
        .catch(() => {
          if (tabRef.current === identity) {
            setItems((prev) =>
              prev.some((it) => it.id === item.id)
                ? prev
                : [...prev, item].sort((a, b) => b.created_at.localeCompare(a.created_at)),
            );
          }
          toast.error(msg("notifications.remove_error"));
        })
        .finally(() => {
          ids.delete(item.id);
          void refreshCounts();
        });
    },
    [tab, identity, refreshCounts],
  );

  // The cleared items belong to the account and the side that the inbox left.
  React.useEffect(() => {
    for (const clear of clears) if (clear.side !== inboxSide(account)) cancelDelete(clear.id);
  }, [identity, account]);

  // "Clear all" goes to the server when its Undo time ends.
  // A cleared item stays in `items` and is left out of the view, so Undo puts it back in its place
  // and a poll in the undo time does not bring it back.
  const held = useHeldDeletes();
  const standing = clears.filter((clear) => held.has(clear.id));
  const cleared = (item: NotificationItem) => standing.some((clear) => inClear(clear, item));
  const last = items.at(-1);
  // Every page after a cleared item is cleared too.
  const allCleared =
    last !== undefined &&
    standing.some((clear) => clear.tab === tab && clear.older && last.created_at <= clear.oldest);
  const shownItems = standing.length ? items.filter((item) => !cleared(item)) : items;
  const shownCounts = {
    focused: standing.reduce((n, clear) => Math.max(0, n - stillUnread(clear).focused), counts.focused),
    everything: standing.reduce(
      (n, clear) => Math.max(0, n - stillUnread(clear).everything),
      counts.everything,
    ),
  };

  const clearAll = (event: React.MouseEvent<HTMLElement>) => {
    const oldest = shownItems.at(-1);
    if (!oldest) return;
    const side = inboxSide(account);
    // The counts are already without the items of a press that waits; the server can refuse it.
    const waiting = [...waitingReads].filter((press) => press.side === side);
    const focused = waiting.reduce((n, { took }) => n + took.focused, shownCounts.focused);
    const everything = waiting.reduce((n, { took }) => n + took.everything, shownCounts.everything);
    const clear: InboxClear = {
      id: `inbox:${crypto.randomUUID()}`,
      side,
      tab,
      ids: new Set(shownItems.map((item) => item.id)),
      oldest: oldest.created_at,
      older: cursor !== null && !allCleared,
      unread: { focused, everything: tab === "everything" ? everything : focused },
      reads: new Set(waiting),
    };
    clears = [...clears.filter(({ id }) => isDeleteHeld(id)), clear];
    const panel = event.currentTarget.closest<HTMLElement>("[role=dialog]");
    deleteWithUndo({
      id: clear.id,
      message: msg("notifications.cleared"),
      failed: msg("notifications.clear_error"),
      send: async () => {
        try {
          await sendClear(clear, () => isDeleteHeld(clear.id));
        } catch (error) {
          // Some of the items can be gone on the server.
          for (const restart of restarts) restart();
          throw error;
        }
        if (!isDeleteHeld(clear.id)) return;
        // From here the server's counts are without the cleared items.
        const unread = stillUnread(clear);
        clear.unread = { ...NO_UNREAD };
        setCounts((prev) => ({
          focused: Math.max(0, prev.focused - unread.focused),
          everything: Math.max(0, prev.everything - unread.everything),
        }));
        void refreshCounts();
      },
      event,
      focusAfter: () => panel?.focus(),
    });
  };

  const own = listOf === identity;
  return {
    counts: shownCounts,
    items: own ? shownItems : [],
    status: own ? status : "loading",
    loadingSince: own ? loadingSince : null,
    hasMore: cursor !== null && !allCleared,
    loadingMore,
    loadMoreFailed,
    loadMore,
    retry,
    markRead,
    markAllRead: () => {
      // The server marks the cleared items read too, so its next counts are without them.
      const { focused, everything } = shownCounts;
      const press: ReadPress = {
        side: inboxSide(account),
        tab,
        took: { focused, everything: tab === "everything" ? everything : focused },
        refused: false,
      };
      for (const { reads } of standing) reads.add(press);
      waitingReads.add(press);
      void markAllRead(() => {
        press.refused = true;
        // The next counts can be equal to the last ones, and then nothing draws the badge again.
        setCounts((prev) => ({ ...prev }));
      }).finally(() => waitingReads.delete(press));
    },
    remove,
    clearAll,
  };
}
