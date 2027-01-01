"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { motion } from "motion/react";
import { toast } from "react-toastify";

import {
  CONVERSATION_DELETED_EVENT,
  ConversationList,
  type ChatListShape,
  copyChatLink,
  editorFolder,
  EVERY_USER_TURN,
  forkConversation,
  groupConversationsByRecency,
  inWorktree,
  isArchivedChat,
  isHostedConversation,
  listSharedChats,
  newChatHref,
  projectOf,
  SchedulesDialog,
  type SharedChatItem,
  useConversationStore,
  useGeneralistPanelStateOptional,
  useWorktreeQuestion,
  workspaceKey,
  workspaceShortName,
} from "@/features/agent-panel";
import { askBeforeDelete, useChatQuestions } from "@/features/desktop-behaviour";
import { OrganisedChats, toggleDone, useOrganisedList } from "@/features/organise-chats";
import { popOutChat } from "@/features/pop-out";
import { useForkPlace } from "@/features/local-engine/fork-place";
import {
  Archive,
  ArrowCounterClockwise,
  ArrowDown,
  ArrowsInSimple,
  ArrowsOutLineVertical,
  ArrowUp,
  ArrowsDownUp,
  ArrowsInLineVertical,
  CalendarBlank,
  CalendarDots,
  ChartLineUp,
  ChatsCircle,
  CheckCircle,
  Checks,
  CircleNotch,
  Clock,
  ClockCountdown,
  ClockCounterClockwise,
  Cloud,
  Desktop,
  Devices,
  DotsSixVertical,
  Envelope,
  Folder,
  FunnelSimple,
  Hourglass,
  List,
  ListBullets,
  Plus,
  Pulse,
  Repeat,
  Rows,
  SortAscending,
  SortDescending,
  TextAa,
  Trash,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/shared/ui/primitives/sheet";
import {
  ignoreForeignPress,
  openMenuByKey,
  SIDEBAR_ROW_ACTIVE_CLASS,
  SIDEBAR_ROW_CLASS,
  SIDEBAR_ROW_HIT_CLASS,
  SIDEBAR_ROW_IDLE_CLASS,
} from "@/shared/ui/sidebar-row";
import { openInEditor } from "@/shared/ui/agent/file-actions";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { webPicked } from "@/shared/lib/api";
import { showWaitingChats } from "@/shared/lib/desktop-badge";
import { setDevicePrefs, useDevicePrefs } from "@/shared/lib/device-prefs";
import { rememberLayout, useLayoutHint } from "@/shared/lib/layout-hint";
import { offerUndo } from "@/shared/lib/undo-action";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { useChatShortcuts, useStatusTitle } from "../hooks/use-chat-shortcuts";
import { applyChatOrder, reorderChatIds } from "../lib/chat-order";
import {
  CHAT_GROUPS_COLLAPSED_KEY,
  readCollapsedGroups,
  toggleCollapsedGroup,
  writeCollapsedGroups,
} from "../lib/collapsed-groups";
import {
  applyGroupOrder,
  bucketChats,
  CHAT_ACTIVITIES,
  CHAT_ENVIRONMENT_ORDER,
  CHAT_GROUP_BYS,
  CHAT_STATUS_ORDER,
  chatStatus,
  DEFAULT_CHAT_VIEW,
  inActivityWindow,
  isDefaultChatView,
  moveGroupKey,
  type ChatActivity,
  type ChatEnvironment,
  type ChatFilter,
  type ChatGroupBy,
  type ChatSort,
  type ChatSortDirection,
  type ChatStatus,
  type ChatView,
} from "../lib/chat-groups";
import { groupByWorkspace } from "../lib/workspace-groups";
import {
  CONTEXT_MENU_PARTS,
  GroupFilterMenu,
  GroupNewButton,
  menuAction,
  menuChoice,
  menuSubmenu,
  SidebarGroupHeader,
  SidebarListEmpty,
  SidebarListError,
  VIEW_MENU_CLASS,
  WorkspaceGroupHeader,
  type GroupFilter,
  type MenuParts,
} from "./WorkspaceGroupHeader";
import { ArchivedChatsDialog, toastArchived } from "./ArchivedChatsDialog";
import { RecentChatSwitcher } from "./RecentChatSwitcher";
import type { SidebarMode } from "../lib/use-sidebar-mode";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { FOCUS_RING_OFFSET } from "@/shared/lib/focus-ring";
import { moveByArrowKeys } from "@/shared/lib/radio-navigation";
import { mergeChatActivity } from "@/shared/ui/sidebar-row-status";
import { HIGHLIGHT_TRANSITION } from "@/shared/ui/motion";

const CHATS_LAYOUT_KEY = "sidebar:chats";
const NO_IDS: ReadonlySet<string> = new Set();

const CHAT_VIEW_KEY = "app.sidebar.chats.view";
// The manual order has its own key and stays in this browser, as the Codex chat list keeps it.
const CHAT_ORDER_KEY = "app.sidebar.chats.order";
// Each group's own filter, by group key, as the Claude app keeps a filter per project.
const CHAT_GROUP_FILTERS_KEY = "app.sidebar.chats.group_filters";
const CHAT_SORTS: readonly ChatSort[] = ["updatedAt", "createdAt", "name", "manual"];
type Icon = React.ComponentType<{ className?: string }>;
type ChatRow = ReturnType<typeof useConversationStore>["conversations"][number];
/** One group of the Chats list; exactly one of the last three fields names its value. */
interface ChatGroup {
  key: string;
  items: ChatRow[];
  folder?: ChatRow["workspace"];
  status?: ChatStatus;
  environment?: ChatEnvironment;
}
/** Where a chat runs. The id tells it, also for a row that the client just made. */
const chatPlace = (row: ChatRow): ChatEnvironment =>
  isLocalMode() && !isHostedConversation(row.id) ? "local" : "cloud";
// The order the user gave the groups with Move up, Move down and Sort A to Z.
const CHAT_GROUP_ORDER_KEY = "app.sidebar.chats.group_order";

/**
 * Read the stored Chats view.
 *
 * Returns:
 *   The stored view, or the default when none is stored or it is not valid.
 */
function readChatView(): ChatView {
  try {
    const raw = JSON.parse(window.localStorage.getItem(CHAT_VIEW_KEY) ?? "null");
    if (!raw || typeof raw !== "object") return DEFAULT_CHAT_VIEW;
    const sort: ChatSort = CHAT_SORTS.includes(raw.sort) ? raw.sort : "updatedAt";
    return {
      sort,
      // A view stored before "Ascending" kept no direction: names ran A to Z, dates newest first.
      direction:
        raw.direction === "asc" || raw.direction === "desc"
          ? raw.direction
          : sort === "name"
            ? "asc"
            : "desc",
      activity: CHAT_ACTIVITIES.includes(raw.activity) ? raw.activity : "all",
      filter: raw.filter === "unread" ? "unread" : "all",
      // A view stored before "Group by" kept "organize": "workspace" for the project groups.
      groupBy: CHAT_GROUP_BYS.includes(raw.groupBy)
        ? raw.groupBy
        : raw.organize === "workspace"
          ? "folder"
          : "date",
    };
  } catch {
    return DEFAULT_CHAT_VIEW;
  }
}

/**
 * Read each group's stored filter.
 *
 * Returns:
 *   The unread-only group keys; an empty set when none is stored or it is not valid.
 */
function readGroupFilters(): ReadonlySet<string> {
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(CHAT_GROUP_FILTERS_KEY) ?? "[]");
    return new Set(
      Array.isArray(raw) ? raw.filter((key): key is string => typeof key === "string") : [],
    );
  } catch {
    return new Set();
  }
}

/**
 * Read a stored list of ids, such as the manual order of the chats or of the groups.
 *
 * Args:
 *   storageKey: The list's storage key.
 *
 * Returns:
 *   The stored ids, or an empty list when none is stored or it is not valid.
 */
function readIdList(storageKey: string): string[] {
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(storageKey) ?? "[]");
    return Array.isArray(raw) ? raw.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

/**
 * Store a list of ids.
 *
 * Args:
 *   storageKey: The list's storage key.
 *   ids: The ids to store.
 */
function writeIdList(storageKey: string, ids: readonly string[]): void {
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(ids));
  } catch {
    // A full or blocked storage keeps the list for this visit only.
  }
}

const MODES = [
  { key: "chats", label: () => msg("sidebar.mode.chats"), Icon: ChatsCircle },
  { key: "optimizations", label: () => msg("sidebar.mode.optimizations"), Icon: ChartLineUp },
] as const;

/**
 * The Chats | Optimizations switch at the top of the sidebar list.
 *
 * Each segment shows only an icon; its name is the accessible name. An orange thumb glides under the chosen segment, and its
 * icon makes one small hop. With reduced motion the thumb moves without the glide.
 *
 * Args:
 *   mode: The shown mode; null selects no segment, while the mode is unknown.
 *   onChange: Called with the mode the user picks.
 *   className: Extra classes for the track.
 */
export function SidebarModeToggle({
  mode,
  onChange,
  className,
}: {
  mode: SidebarMode | null;
  onChange: (next: SidebarMode) => void;
  className?: string;
}) {
  const thumbId = React.useId();
  return (
    <div
      role="tablist"
      aria-label={msg("sidebar.mode.aria")}
      onKeyDown={moveByArrowKeys}
      className={cn(
        "flex gap-1 rounded-[calc(var(--radius-soft)+0.25rem)] border border-sidebar-border/50 bg-muted/70 p-1",
        className,
      )}
    >
      {MODES.map(({ key, label, Icon }, index) => {
        const selected = mode === key;
        return (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={selected}
            // With no mode yet, the first segment takes Tab.
            tabIndex={selected || (mode === null && index === 0) ? 0 : -1}
            aria-label={label()}
            // The setup tour's agent stop points here, as the Chats view opens the agent.
            data-setup={key === "chats" ? "agent" : undefined}
            onClick={() => onChange(key)}
            className={cn(
              "group relative flex min-h-[44px] flex-1 cursor-pointer items-center justify-center rounded-soft px-2 transition-colors duration-200 lg:min-h-8",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              selected ? "text-primary-foreground" : "text-foreground/60 hover:text-foreground",
              FOCUS_RING_OFFSET,
            )}
          >
            {selected && (
              <motion.span
                layoutId={thumbId}
                aria-hidden="true"
                className="absolute inset-0 rounded-[inherit] bg-primary-fill shadow-[0_4px_14px_-6px] shadow-primary-fill/70"
                transition={HIGHLIGHT_TRANSITION}
              />
            )}
            <span
              key={selected ? "on" : "off"}
              className={cn(
                "relative flex",
                selected &&
                  "motion-safe:animate-[choice-icon-settle_480ms_cubic-bezier(0.16,1,0.3,1)]",
                !selected &&
                  "transition-transform duration-200 group-hover:-translate-y-px motion-reduce:transition-none",
              )}
            >
              <Icon className="size-5" aria-hidden="true" />
            </span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * Tell the panel to stop the chat's live stream, then delete the chat.
 * The stream stops first, so no running turn saves to a chat the server
 * deletes. A failed delete keeps the chat in the list; it opens again from the server.
 *
 * Args:
 *   id: The chat to delete.
 *   remove: The store's delete; resolves true when the server deleted the chat.
 *
 * Returns:
 *   Whether the chat is gone.
 */
export async function deleteChat(
  id: string,
  remove: (id: string) => Promise<boolean>,
): Promise<boolean> {
  window.dispatchEvent(new CustomEvent(CONVERSATION_DELETED_EVENT, { detail: id }));
  return remove(id);
}

const SHOW_ALL = { filter: DEFAULT_CHAT_VIEW.filter, activity: DEFAULT_CHAT_VIEW.activity };

/**
 * The sidebar's Chats view: the agent chat history. A click opens the chat full screen.
 *
 * Args:
 *   active: Whether the view shows. The list loads only then.
 *   onNavigate: Called after a pick or a new chat, so a sheet can close.
 */
export function SidebarChats({ active, onNavigate }: { active: boolean; onNavigate?: () => void }) {
  // The sheet of a phone has the same list, and the window has one badge, title and set of keys.
  const main = !onNavigate;
  // The Dock badge and the keys of the desktop app need the chats while the list is hidden too.
  const inDesktop = typeof window !== "undefined" && Boolean(window.skynetDesktop);
  const store = useConversationStore({ enabled: active || (main && inDesktop), poll: true });
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const panel = useGeneralistPanelStateOptional();
  const liveBusy = panel?.busyChatIds ?? NO_IDS;
  const liveWaiting = panel?.waitingChatIds ?? NO_IDS;
  const chatActivity = React.useMemo(
    () => mergeChatActivity({ busy: liveBusy, waiting: liveWaiting }, store.serverActivity),
    [liveBusy, liveWaiting, store.serverActivity],
  );
  // The chat on view is the one the URL opens; off /chat no row is on view.
  const activeId =
    pathname === "/chat" ? (searchParams.get("chat") ?? panel?.activeChatId ?? null) : null;

  const waitingCount = chatActivity.waiting.size;
  React.useEffect(() => {
    if (main) showWaitingChats(waitingCount);
  }, [main, waitingCount]);
  useStatusTitle(
    !main || !activeId
      ? null
      : chatActivity.waiting.has(activeId)
        ? msg("sidebar.chats.status_waiting")
        : chatActivity.busy.has(activeId)
          ? msg("sidebar.chats.status_working")
          : null,
    main && activeId ? store.conversations.find((chat) => chat.id === activeId)?.title : null,
  );

  const [view, setView] = React.useState<ChatView>(DEFAULT_CHAT_VIEW);
  // The stored view loads after the first paint, so server and client markup match.
  const [order, setOrder] = React.useState<string[]>([]);
  const [groupOrder, setGroupOrder] = React.useState<string[]>([]);
  const { sidebarGroupOrder } = useDevicePrefs();
  React.useEffect(() => {
    setView(readChatView());
    setOrder(readIdList(CHAT_ORDER_KEY));
    setGroupOrder(readIdList(CHAT_GROUP_ORDER_KEY));
  }, []);
  const changeView = React.useCallback((patch: Partial<ChatView>) => {
    setView((current) => {
      const next = { ...current, ...patch };
      try {
        window.localStorage.setItem(CHAT_VIEW_KEY, JSON.stringify(next));
      } catch {
        // A full or blocked storage keeps the view for this visit only.
      }
      return next;
    });
  }, []);

  const { unreadIds, markSeen } = store;
  const [conversations, archivedChats] = React.useMemo(
    () => [
      store.conversations.filter((chat) => !isArchivedChat(chat)),
      store.conversations.filter(isArchivedChat),
    ],
    [store.conversations],
  );
  // The poll gives a new list often, so the "Last activity" window moves with it.
  const [now, setNow] = React.useState(0);
  React.useEffect(() => setNow(Date.now()), [conversations, view.activity]);
  const rows = React.useMemo(() => {
    const time = (iso: string | null | undefined) => new Date(iso ?? 0).getTime() || 0;
    const shown = conversations.filter(
      (c) =>
        (view.filter !== "unread" || unreadIds.has(c.id)) &&
        (now === 0 || inActivityWindow(time(c.updatedAt), view.activity, now)),
    );
    const sign = view.direction === "asc" ? 1 : -1;
    if (view.sort === "name")
      return [...shown].sort(
        (a, b) =>
          sign * a.title.localeCompare(b.title, undefined, { sensitivity: "base", numeric: true }),
      );
    if (view.sort === "manual")
      return applyChatOrder(
        [...shown].sort((a, b) => time(b.updatedAt) - time(a.updatedAt)),
        order,
      );
    const field = view.sort === "createdAt" ? "createdAt" : "updatedAt";
    return [...shown].sort((a, b) => sign * (time(a[field]) - time(b[field])));
  }, [conversations, unreadIds, view.filter, view.sort, view.direction, view.activity, now, order]);

  // "date" and "none" show one list; the other ways show one group for each value.
  const groups = React.useMemo((): readonly ChatGroup[] | null => {
    let natural: ChatGroup[];
    switch (view.groupBy) {
      case "folder":
        natural = groupByWorkspace(
          rows,
          (row) => (row.workspace ? workspaceKey(row.workspace) : null),
          (row) =>
            new Date((sidebarGroupOrder === "created" ? row.createdAt : row.updatedAt) ?? 0).getTime() || 0,
        ).flatMap((group): ChatGroup[] =>
          group.key !== null
            ? // The key without a prefix keeps the project groups that a user closed before "Group by".
              [{ key: group.key, items: group.items, folder: group.items[0]?.workspace }]
            : // As in the Claude app, the chats with no folder go under the place where they run.
              // The stored key "none" stays with this computer, and with the one place of the web app.
              bucketChats(group.items, CHAT_ENVIRONMENT_ORDER, chatPlace).map((bucket) => ({
                key: isLocalMode() && bucket.key === "cloud" ? "none:cloud" : "none",
                items: bucket.items,
                environment: bucket.key,
              })),
        );
        break;
      case "status":
        natural = bucketChats(rows, CHAT_STATUS_ORDER, (row) =>
          chatStatus(row.id, chatActivity, unreadIds),
        ).map((bucket) => ({ key: `status:${bucket.key}`, items: bucket.items, status: bucket.key }));
        break;
      case "environment":
        natural = bucketChats(rows, CHAT_ENVIRONMENT_ORDER, chatPlace).map((bucket) => ({
          // The web app stored its one group as "local"; the key stays, so a closed group stays closed.
          key: `environment:${isLocalMode() ? bucket.key : "local"}`,
          items: bucket.items,
          environment: bucket.key,
        }));
        break;
      default:
        return null;
    }
    return sidebarGroupOrder === "manual" ? applyGroupOrder(natural, groupOrder) : natural;
  }, [view.groupBy, rows, chatActivity, unreadIds, groupOrder, sidebarGroupOrder]);
  // Only "Group by date" with a date sort shows the date labels.
  const showsDates = view.groupBy === "date" && view.sort !== "name";
  const listSort = view.sort === "createdAt" ? "createdAt" : "updatedAt";
  // The stored closed groups load after the first paint, as the view does.
  const [collapsed, setCollapsed] = React.useState<ReadonlySet<string>>(NO_IDS);
  const [unreadGroups, setUnreadGroups] = React.useState<ReadonlySet<string>>(NO_IDS);
  React.useEffect(() => {
    setCollapsed(readCollapsedGroups(CHAT_GROUPS_COLLAPSED_KEY));
    setUnreadGroups(readGroupFilters());
  }, []);
  const toggleGroup = React.useCallback((key: string) => {
    setCollapsed((current) => toggleCollapsedGroup(CHAT_GROUPS_COLLAPSED_KEY, current, key));
  }, []);
  const setCollapsedGroups = (keys: Iterable<string>) =>
    setCollapsed(writeCollapsedGroups(CHAT_GROUPS_COLLAPSED_KEY, keys));
  // A stored group that is not on view (empty, filtered out, or of another "Group by" way) keeps its place.
  const storeGroupOrder = (shownKeys: readonly string[], movedKeys: readonly string[]) => {
    const next = reorderChatIds(groupOrder, shownKeys, movedKeys);
    setGroupOrder(next);
    writeIdList(CHAT_GROUP_ORDER_KEY, next);
    // A move by hand must show, so it ends an order by date.
    setDevicePrefs({ sidebarGroupOrder: "manual" });
  };
  const changeGroupFilter = React.useCallback((key: string, filter: GroupFilter) => {
    setUnreadGroups((current) => {
      const next = new Set(current);
      if (filter === "unread") next.add(key);
      else next.delete(key);
      try {
        window.localStorage.setItem(CHAT_GROUP_FILTERS_KEY, JSON.stringify([...next]));
      } catch {
        // A full or blocked storage keeps the filter for this visit only.
      }
      return next;
    });
  }, []);
  const clearGroupFilters = React.useCallback(() => {
    setUnreadGroups(NO_IDS);
    try {
      window.localStorage.removeItem(CHAT_GROUP_FILTERS_KEY);
    } catch {
      // A blocked storage keeps the stored filters; this visit shows none.
    }
  }, []);

  const reorder = React.useCallback(
    (movedIds: string[]) => {
      const next = reorderChatIds(
        order,
        rows.map((row) => row.id),
        movedIds,
      );
      setOrder(next);
      writeIdList(CHAT_ORDER_KEY, next);
    },
    [order, rows],
  );

  const pick = React.useCallback(
    (id: string) => {
      store.markSeen(id);
      router.push(`/chat?chat=${encodeURIComponent(id)}`);
      onNavigate?.();
    },
    [store, router, onNavigate],
  );

  const startChat = (workspace: ChatRow["workspace"] | null) => {
    // The project's button starts a chat with the default worktree choice, not another chat's one.
    router.push(newChatHref(workspace ? projectOf(workspace) : null));
    onNavigate?.();
  };
  const startOnBranch = (workspace: NonNullable<ChatRow["workspace"]>) => {
    const { worktreePath, worktreeBranch } = workspace;
    if (!worktreePath) return;
    router.push(
      newChatHref(inWorktree(workspace, { path: worktreePath, branch: worktreeBranch ?? null })),
    );
    onNavigate?.();
  };
  const { removeChat, question: worktreeQuestion } = useWorktreeQuestion();
  const { askForkPlace, forkPlaceQuestion } = useForkPlace();

  const remove = React.useCallback(
    async (id: string) => {
      if (await removeChat(id, (gone) => deleteChat(gone, store.remove)))
        toast.success(msg("auto.features.agent.panel.components.conversationdrawer.deleted"));
      else toast.error(msg("sidebar.chats.delete_failed"));
    },
    [store, removeChat],
  );

  const archive = async (id: string) => {
    if (await store.setArchived(id, true)) toastArchived(() => void store.setArchived(id, false));
  };
  const asking = useChatQuestions({
    archive: (id) => void archive(id),
    unpin: (id) => {
      void store.togglePin(id, false);
      offerUndo(() => void store.togglePin(id, true));
    },
  });
  const askedChat = (id: string) => ({
    id,
    title:
      store.conversations.find((row) => row.id === id)?.title ||
      msg("auto.features.agent.panel.components.conversationdrawer.untitled"),
  });
  const togglePin = (id: string, pinned: boolean) => {
    if (pinned) void store.togglePin(id, true);
    else asking.unpin(askedChat(id));
  };

  const organised = useOrganisedList({
    active,
    rows,
    order,
    busy: chatActivity.busy,
    waiting: chatActivity.waiting,
    unread: unreadIds,
    placeOf: chatPlace,
  });
  // As the list shows them: pinned chats first in each group, and no chat of a closed group.
  const shownIds = (groups ?? [{ key: "", items: rows }]).flatMap(({ key, items }) => {
    if (groups && collapsed.has(key)) return [];
    const shown =
      groups && unreadGroups.has(key) ? items.filter((row) => unreadIds.has(row.id)) : items;
    const byDate = groupConversationsByRecency([...shown], listSort, !showsDates);
    return byDate.flatMap((group) => group.rows.map((row) => row.id));
  });
  useChatShortcuts(main, {
    ids: organised.on ? organised.shownIds : shownIds,
    activeId,
    onNew: () => startChat(null),
    onPick: pick,
    onTogglePin: (id) => {
      const chat = store.conversations.find((row) => row.id === id);
      if (chat) togglePin(id, !chat.pinned);
    },
    onMarkUnread: store.markUnread,
    onPopOut: popOutChat,
    onRegenerateTitle: (id) => void store.regenerateTitle(id),
    onOpenEditor: (id) => {
      const folder = editorFolder(store.conversations.find((row) => row.id === id)?.workspace);
      if (folder) openInEditor(folder);
      return folder !== null;
    },
    onNewLocal: (id) => {
      const workspace = store.conversations.find((row) => row.id === id)?.workspace;
      if (workspace?.provider !== "local") return false;
      router.push(newChatHref({ ...projectOf(workspace), envMode: "local" }));
      onNavigate?.();
      return true;
    },
    onCopyLink: copyChatLink,
    onToggleDone: (id) => organised.on && toggleDone(id),
  });

  const [listing, setListing] = React.useState(false);
  const [listingArchived, setListingArchived] = React.useState(false);

  // The chats of the group whose "Delete all chats" waits for the user's confirm.
  // The ids stay after the dialog closes, so its count does not change while it fades out.
  const [deletingIds, setDeletingIds] = React.useState<readonly string[]>([]);
  const [confirmingDelete, setConfirmingDelete] = React.useState(false);
  const removeAll = async (ids: readonly string[]) => {
    let deleted = 0;
    // One after the other: a shared worktree gets its question at the last chat that uses it.
    for (const id of ids)
      if (await removeChat(id, (gone) => deleteChat(gone, store.remove))) deleted += 1;
    const failed = ids.length - deleted;
    if (deleted > 0) toast.success(formatMsg("sidebar.chats.deleted_count", { count: deleted }));
    if (failed > 0) toast.error(formatMsg("sidebar.chats.delete_failed_count", { count: failed }));
  };

  // One fork at a time: a second click during the call would save a second fork.
  const forkingRef = React.useRef(false);
  const fork = React.useCallback(
    async (id: string) => {
      if (forkingRef.current) return;
      forkingRef.current = true;
      try {
        const forked = await forkConversation(id, EVERY_USER_TURN, askForkPlace);
        if (forked === undefined) return;
        if (!forked) {
          toast.error(msg("agent.fork.failed"));
          return;
        }
        store.upsertFromMeta(forked.id, forked.title);
        // The upsert row has no repository; the list read fills it in.
        store.resync();
        pick(forked.id);
      } finally {
        forkingRef.current = false;
      }
    },
    [store, pick, askForkPlace],
  );

  // The view can hide every chat; then the empty text must not say that no chat exists.
  const emptyTitle =
    conversations.length === 0
      ? msg("auto.features.agent.panel.components.conversationdrawer.empty")
      : view.filter === "unread" && view.activity === "all"
        ? msg("sidebar.chats.no_unreads")
        : msg("sidebar.chats.no_match");
  const groupBys: ReadonlyArray<{ value: ChatGroupBy; label: string; Icon: Icon }> = [
    { value: "date", label: msg("sidebar.chats.group_date"), Icon: CalendarDots },
    { value: "status", label: msg("sidebar.chats.group_status"), Icon: Pulse },
    { value: "folder", label: msg("sidebar.chats.group_folder"), Icon: Folder },
    { value: "environment", label: msg("sidebar.chats.group_environment"), Icon: Devices },
    { value: "none", label: msg("sidebar.chats.group_none"), Icon: List },
  ];
  // The same idea has the same icon as in the Optimizations menu (SidebarHeadingActions).
  const sorts: ReadonlyArray<{ value: ChatSort; label: string; Icon: Icon }> = [
    { value: "name", label: msg("sidebar.chats.sort_name"), Icon: TextAa },
    { value: "createdAt", label: msg("sidebar.chats.sort_date_created"), Icon: CalendarBlank },
    { value: "updatedAt", label: msg("sidebar.chats.last_activity"), Icon: Clock },
    { value: "manual", label: msg("sidebar.chats.sort_manual"), Icon: DotsSixVertical },
  ];
  const directions: ReadonlyArray<{ value: ChatSortDirection; label: string; Icon: Icon }> = [
    { value: "desc", label: msg("sidebar.chats.sort_desc"), Icon: SortDescending },
    { value: "asc", label: msg("sidebar.chats.sort_asc"), Icon: SortAscending },
  ];
  const activities: ReadonlyArray<{ value: ChatActivity; label: string; Icon: Icon }> = [
    { value: "1", label: msg("sidebar.chats.activity_1d"), Icon: ClockCountdown },
    { value: "3", label: msg("sidebar.chats.activity_3d"), Icon: ClockCountdown },
    { value: "7", label: msg("sidebar.chats.activity_7d"), Icon: ClockCountdown },
    { value: "30", label: msg("sidebar.chats.activity_30d"), Icon: ClockCountdown },
    { value: "all", label: msg("sidebar.chats.activity_all"), Icon: ListBullets },
  ];
  const filters: ReadonlyArray<{ value: ChatFilter; label: string; Icon: Icon }> = [
    { value: "all", label: msg("sidebar.chats.filter_all"), Icon: ListBullets },
    { value: "unread", label: msg("sidebar.chats.filter_unreads"), Icon: Envelope },
  ];
  const statusLabels: Record<ChatStatus, string> = {
    waiting: msg("sidebar.chats.status_waiting"),
    unread: msg("sidebar.chats.status_unread"),
    working: msg("sidebar.chats.status_working"),
    done: msg("sidebar.chats.status_done"),
  };
  const environmentLabels: Record<ChatEnvironment, string> = {
    local: msg("sidebar.chats.env_local"),
    cloud: msg("sidebar.chats.env_cloud"),
  };
  const statusIcons: Record<ChatStatus, Icon> = {
    waiting: Hourglass,
    unread: Envelope,
    working: CircleNotch,
    done: CheckCircle,
  };
  const environmentIcons: Record<ChatEnvironment, Icon> = { local: Desktop, cloud: Cloud };
  const groupLabel = (group: ChatGroup) =>
    group.status
      ? statusLabels[group.status]
      : group.environment
        ? environmentLabels[group.environment]
        : workspaceShortName(group.folder!);
  const isDefaultView = isDefaultChatView(view, unreadGroups) && groupOrder.length === 0;

  /** Render the choices of what shows, the other lists and "Mark all as read". */
  const appMenuItems = (P: MenuParts) => (
    <>
      {menuSubmenu(
        P,
        Clock,
        msg("sidebar.chats.last_activity"),
        null,
        activities.map((o) =>
          menuChoice(
            P,
            `a-${o.value}`,
            o.label,
            o.value === view.activity,
            () => changeView({ activity: o.value }),
            false,
            o.Icon,
          ),
        ),
      )}
      {menuSubmenu(
        P,
        FunnelSimple,
        msg("sidebar.chats.show"),
        null,
        filters.map((o) =>
          menuChoice(
            P,
            `f-${o.value}`,
            o.label,
            o.value === view.filter,
            () => changeView({ filter: o.value }),
            false,
            o.Icon,
          ),
        ),
      )}
      <P.Separator />
      {menuAction(P, "schedules", Repeat, msg("chat_schedule.all"), () => setListing(true))}
      {menuAction(P, "archived", Archive, msg("sidebar.chats.archived_title"), () =>
        setListingArchived(true),
      )}
      {menuAction(
        P,
        "mark-all-read",
        Checks,
        msg("sidebar.chats.mark_all_read"),
        () => {
          for (const id of unreadIds) markSeen(id);
        },
        { disabled: unreadIds.size === 0 },
      )}
    </>
  );

  /**
   * Render the group and sort options. The list's right-click menu and each group
   * heading's right-click menu show them.
   */
  const viewMenuItems = (P: MenuParts) => (
    <>
      {menuSubmenu(
        P,
        Rows,
        msg("sidebar.chats.group_by"),
        groupBys.find((o) => o.value === view.groupBy)?.label ?? null,
        groupBys.map((o) =>
          menuChoice(
            P,
            `g-${o.value}`,
            o.label,
            o.value === view.groupBy,
            () => changeView({ groupBy: o.value }),
            false,
            o.Icon,
          ),
        ),
      )}
      {menuSubmenu(
        P,
        ArrowsDownUp,
        msg("sidebar.chats.sort_label"),
        null,
        <>
          {sorts.map((o) =>
            menuChoice(
              P,
              `s-${o.value}`,
              o.label,
              o.value === view.sort,
              // Names start at A and dates at the newest, as before the direction choice.
              () => changeView({ sort: o.value, direction: o.value === "name" ? "asc" : "desc" }),
              false,
              o.Icon,
            ),
          )}
          <P.Separator />
          {directions.map((o) =>
            menuChoice(
              P,
              `d-${o.value}`,
              o.label,
              view.sort !== "manual" && o.value === view.direction,
              () => changeView({ direction: o.value }),
              view.sort === "manual",
              o.Icon,
            ),
          )}
        </>,
      )}
      {appMenuItems(P)}
      {menuAction(
        P,
        "reset",
        ArrowCounterClockwise,
        msg("sidebar.chats.reset_defaults"),
        () => {
          changeView(DEFAULT_CHAT_VIEW);
          clearGroupFilters();
          setGroupOrder([]);
          writeIdList(CHAT_GROUP_ORDER_KEY, []);
        },
        { disabled: isDefaultView },
      )}
    </>
  );

  const shapeHint = useLayoutHint<ChatListShape>(CHATS_LAYOUT_KEY);
  const organisedShape = organised.on ? organised.shape : null;
  // The store is idle before its first read, so an empty list counts only after a read.
  const sawLoading = React.useRef(false);
  React.useEffect(() => {
    if (store.loading) sawLoading.current = true;
    // A failed read has no count to remember.
    if (store.loading || store.loadFailed || store.swapping) return;
    if (rows.length === 0 && !sawLoading.current) return;
    const dates = showsDates && view.sort !== "manual";
    const shape: ChatListShape = organisedShape
      ? organisedShape
      : groups
      ? {
          heading: "group",
          groups: groups.map((group) => {
            if (collapsed.has(group.key)) return 0;
            return unreadGroups.has(group.key)
              ? group.items.filter((row) => unreadIds.has(row.id)).length
              : group.items.length;
          }),
        }
      : dates
        ? {
            heading: "date",
            groups: groupConversationsByRecency(rows, listSort, false).map((g) => g.rows.length),
          }
        : { heading: "none", groups: rows.length > 0 ? [rows.length] : [] };
    rememberLayout(CHATS_LAYOUT_KEY, shape);
  }, [
    store.loading,
    store.loadFailed,
    store.swapping,
    rows,
    groups,
    collapsed,
    unreadGroups,
    unreadIds,
    showsDates,
    listSort,
    view.sort,
    organisedShape,
  ]);

  const groupBones =
    shapeHint?.heading === "group" && (Boolean(store.swapping) || rows.length === 0);
  const side = webPicked() ? "hosted" : "local";
  const wait = useWait({
    key: `chat-list:${side}`,
    subject: side,
    active: store.swapping || (store.loading && rows.length === 0),
    failed: store.loadFailed,
    skeletonFirst: true,
  });

  const chatActions = {
    onPick: pick,
    onRename: store.rename,
    onToggleRead: (id: string, read: boolean) =>
      read ? store.markSeen(id) : store.markUnread(id),
    onFork: fork,
    onNewOnBranch: startOnBranch,
    onTogglePin: togglePin,
    onRegenerateTitle: (id: string) => void store.regenerateTitle(id),
    onArchive: (id: string) => asking.archive(askedChat(id)),
    onDelete: remove,
  };
  const list = (items: ChatRow[], flat: boolean) => (
    <ConversationList
      conversations={items}
      loading={flat ? false : store.loading}
      swapping={flat ? undefined : store.swapping}
      skeletonShape={shapeHint}
      activeId={activeId}
      unreadIds={unreadIds}
      busyIds={chatActivity.busy}
      waitingIds={chatActivity.waiting}
      sortBy={listSort}
      onReorder={view.sort === "manual" ? reorder : undefined}
      flat={flat || !showsDates}
      // The heading of a folder group already names the project.
      hideWorkspace={view.groupBy === "folder"}
      {...chatActions}
    />
  );

  /** Render the right-click menu of one group heading; it hides the items that do nothing. */
  const groupMenu = (
    group: ChatGroup,
    index: number,
    shownGroups: readonly ChatGroup[],
    items: readonly ChatRow[],
  ) => {
    const P = CONTEXT_MENU_PARTS;
    const shownKeys = shownGroups.map((g) => g.key);
    const item = (key: string, IconOf: Icon, label: string, onSelect: () => void) =>
      menuAction(P, key, IconOf, label, onSelect);
    const several = shownKeys.length > 1;
    return (
      <>
        {item("new", Plus, msg("sidebar.chats.new_session"), () => startChat(group.folder ?? null))}
        {several && <P.Separator />}
        {index > 0 &&
          item("up", ArrowUp, msg("sidebar.chats.move_up"), () =>
            storeGroupOrder(shownKeys, moveGroupKey(shownKeys, group.key, -1)),
          )}
        {index < shownKeys.length - 1 &&
          item("down", ArrowDown, msg("sidebar.chats.move_down"), () =>
            storeGroupOrder(shownKeys, moveGroupKey(shownKeys, group.key, 1)),
          )}
        {several &&
          item("az", TextAa, msg("sidebar.chats.sort_a_z"), () =>
            storeGroupOrder(
              shownKeys,
              [...shownGroups]
                .sort((a, b) =>
                  groupLabel(a).localeCompare(groupLabel(b), undefined, {
                    sensitivity: "base",
                    numeric: true,
                  }),
                )
                .map((g) => g.key),
            ),
          )}
        <P.Separator />
        {several &&
          item("others", ArrowsInSimple, msg("sidebar.chats.collapse_others"), () =>
            setCollapsedGroups([...collapsed, ...shownKeys].filter((key) => key !== group.key)),
          )}
        {item("collapse", ArrowsInLineVertical, msg("sidebar.chats.collapse_all"), () =>
          setCollapsedGroups([...collapsed, ...shownKeys]),
        )}
        {item("expand", ArrowsOutLineVertical, msg("sidebar.chats.expand_all"), () =>
          setCollapsedGroups([...collapsed].filter((key) => !shownKeys.includes(key))),
        )}
        {items.length > 0 && (
          <>
            <P.Separator />
            {menuAction(
              P,
              "delete-all",
              Trash,
              formatMsg("sidebar.chats.delete_all", { count: items.length }),
              () => {
                const ids = items.map((row) => row.id);
                askBeforeDelete(
                  () => {
                    setDeletingIds(ids);
                    setConfirmingDelete(true);
                  },
                  () => void removeAll(ids),
                );
              },
              { destructive: true },
            )}
          </>
        )}
        <P.Separator />
        {viewMenuItems(P)}
      </>
    );
  };

  const renderGroup = (group: ChatGroup, index: number, shownGroups: readonly ChatGroup[]) => {
    const open = !collapsed.has(group.key);
    const filter: GroupFilter = unreadGroups.has(group.key) ? "unread" : "all";
    const items =
      filter === "unread" ? group.items.filter((row) => unreadIds.has(row.id)) : group.items;
    const onFilterChange = (next: GroupFilter) => changeGroupFilter(group.key, next);
    const menu = groupMenu(group, index, shownGroups, items);
    const header =
      group.status || group.environment ? (
        <SidebarGroupHeader
          label={groupLabel(group)}
          icon={group.status ? statusIcons[group.status] : environmentIcons[group.environment!]}
          open={open}
          onToggle={() => toggleGroup(group.key)}
          menu={menu}
          actions={
            <>
              <GroupFilterMenu filter={filter} onChange={onFilterChange} />
              <GroupNewButton
                label={msg("sidebar.chats.new_session")}
                onClick={() => startChat(null)}
              />
            </>
          }
        />
      ) : (
        <WorkspaceGroupHeader
          workspace={group.folder ?? null}
          open={open}
          onToggle={() => toggleGroup(group.key)}
          onNew={() => startChat(group.folder ?? null)}
          filter={filter}
          onFilterChange={onFilterChange}
          menu={menu}
        />
      );
    return (
      <div key={group.key} className="[&:first-child>div:first-child]:mt-2">
        {header}
        {open &&
          (items.length > 0 ? (
            list(items, true)
          ) : (
            <p className="flex min-h-9 items-center ps-2.5 text-sm text-muted-foreground">
              {msg("sidebar.chats.no_unreads")}
            </p>
          ))}
      </div>
    );
  };

  return (
    <>
      {/* A right-click on the list opens the group and sort options, as in the Claude app.
          A group heading's own menu repeats them, and a press there does not open this one.
          The area fills the pane and takes focus, so the menu opens in every grouping and from
          an empty list. The space under the rows is for touch: a long press on a row does not
          open this menu, and a full list with no groups has no other free area. */}
      {organised.on ? (
        <OrganisedChats
          {...organised.list}
          load={
            store.loading || store.swapping ? "loading" : store.loadFailed ? "failed" : "ready"
          }
          onRetry={() => void store.refresh()}
          // The rows of the other side must not show under this side's name.
          chats={store.swapping ? [] : organised.list.chats}
          order={order}
          onOrder={(ids) => {
            setOrder(ids);
            writeIdList(CHAT_ORDER_KEY, ids);
          }}
          emptyText={emptyTitle}
          skeletonShape={shapeHint}
          moreItems={
            <>
              {appMenuItems(CONTEXT_MENU_PARTS)}
              {menuAction(
                CONTEXT_MENU_PARTS,
                "reset",
                ArrowCounterClockwise,
                msg("sidebar.chats.reset_defaults"),
                () => {
                  organised.reset();
                  changeView(SHOW_ALL);
                },
                {
                  disabled:
                    organised.isDefault &&
                    view.filter === SHOW_ALL.filter &&
                    view.activity === SHOW_ALL.activity,
                },
              )}
            </>
          }
          onNewIn={startChat}
          activeId={activeId}
          list={chatActions}
        >
          <SharedChats active={active} onNavigate={onNavigate} />
        </OrganisedChats>
      ) : (
        <ContextMenu>
          <ContextMenuTrigger
            asChild
            onContextMenu={ignoreForeignPress}
            onPointerDown={ignoreForeignPress}
          >
            <div
              role="group"
              aria-label={msg("sidebar.mode.chats")}
              tabIndex={0}
              onKeyDown={openMenuByKey}
              className="min-h-full rounded-lg pb-12 [&_.swap-in_div.uppercase]:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
            >
              {groups && rows.length > 0 && !store.swapping ? (
                groups.map((group, index, shown) => renderGroup(group, index, shown))
              ) : rows.length === 0 && store.loadFailed && !store.swapping ? (
                <SidebarListError
                  message={msg("sidebar.chats.load_failed")}
                  onRetry={() => void store.refresh()}
                  retrying={store.loading}
                />
              ) : rows.length === 0 && !store.loading && !store.swapping ? (
                <SidebarListEmpty icon={ChatsCircle} title={emptyTitle} />
              ) : (
                // The first heading sits as far from the mode switch as in the Optimizations list,
                // and the date labels start on the line of the rows. The bones of group headings bring
                // that space themselves, as the loaded groups do.
                <div className={cn("relative", !groupBones && "pt-2", "[&_div.uppercase]:ps-2.5")}>
                  {list(rows, false)}
                  <WaitProgress wait={wait} label={msg("sidebar.chats.loading")} floating />
                </div>
              )}
              <SharedChats active={active} onNavigate={onNavigate} />
            </div>
          </ContextMenuTrigger>
          <ContextMenuContent className={VIEW_MENU_CLASS}>
            {viewMenuItems(CONTEXT_MENU_PARTS)}
          </ContextMenuContent>
        </ContextMenu>
      )}
      <SchedulesDialog
        open={listing}
        onOpenChange={setListing}
        source={side}
        onOpenChat={pick}
      />
      <ArchivedChatsDialog
        open={listingArchived}
        onOpenChange={setListingArchived}
        chats={archivedChats.filter(({ id }) => !organised.hiddenIds.has(id))}
        onOpenChat={pick}
        onUnarchive={(id) => void store.setArchived(id, false)}
      />
      <ConfirmDialog
        open={confirmingDelete}
        onOpenChange={setConfirmingDelete}
        variant="danger"
        title={formatMsg("sidebar.chats.delete_all_title", { count: deletingIds.length })}
        description={msg("sidebar.chats.delete_all_body")}
        confirmLabel={msg("auto.features.agent.panel.components.conversationdrawer.delete")}
        cancelLabel={msg("auto.features.agent.panel.components.conversationdrawer.cancel")}
        onConfirm={() => {
          // A second click while the dialog fades out must not delete again.
          if (confirmingDelete) void removeAll(deletingIds);
          setConfirmingDelete(false);
        }}
      />
      {asking.questions}
      {worktreeQuestion}
      {forkPlaceQuestion}
      {main && (
        <RecentChatSwitcher
          chats={conversations.filter(({ id }) => !organised.hiddenIds.has(id))}
          activeId={activeId}
          onPick={pick}
        />
      )}
    </>
  );
}

/**
 * The chats that other users shared with the reader by invite. A viewer's row
 * opens the read-only shared view; an editor's row opens the real chat. The
 * section shows only when the list has a chat.
 */
function SharedChats({ active, onNavigate }: { active: boolean; onNavigate?: () => void }) {
  const [items, setItems] = React.useState<SharedChatItem[]>([]);
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  React.useEffect(() => {
    if (!active) return;
    let live = true;
    void listSharedChats().then((next) => {
      if (live) setItems(next);
    });
    return () => {
      live = false;
    };
  }, [active]);
  if (items.length === 0) return null;
  const untitled = msg("auto.features.agent.panel.components.conversationdrawer.untitled");
  return (
    <>
      <p className="mt-4 flex h-9 items-center truncate ps-2.5 text-sm text-muted-foreground">
        {msg("sidebar.chats.shared_with_me")}
      </p>
      <div className="pt-1">
        {items.map((item) => {
          const editor = item.role === "editor";
          const href = editor
            ? `/chat?chat=${encodeURIComponent(item.conversationId)}`
            : `/chat/share/${encodeURIComponent(item.token)}`;
          const onView = editor
            ? pathname === "/chat" && searchParams.get("chat") === item.conversationId
            : pathname === href;
          const title = item.title.trim() || untitled;
          return (
            <div
              key={item.token}
              className={cn(
                SIDEBAR_ROW_CLASS,
                onView
                  ? SIDEBAR_ROW_ACTIVE_CLASS
                  : cn(SIDEBAR_ROW_IDLE_CLASS, "text-muted-foreground"),
              )}
            >
              <button
                type="button"
                onClick={() => {
                  router.push(href);
                  onNavigate?.();
                }}
                aria-current={onView ? "page" : undefined}
                className={cn(SIDEBAR_ROW_HIT_CLASS, "cursor-pointer focus-visible:outline-none")}
              >
                <span
                  className="block min-w-0 flex-1 truncate font-medium leading-tight"
                  title={title}
                  dir="auto"
                >
                  {title}
                </span>
                <span className="min-w-0 max-w-[40%] shrink truncate text-[0.75rem] text-muted-foreground">
                  {item.owner}
                </span>
              </button>
            </div>
          );
        })}
      </div>
    </>
  );
}

/**
 * The phone's way to the chat list: a button that opens the Chats view in a sheet.
 * The phone shell has no sidebar.
 */
export function ChatHistoryButton() {
  const [open, setOpen] = React.useState(false);
  const label = msg("sidebar.mode.chats");
  // The Sheet's side is physical: the start edge is left in LTR, right in RTL.
  const side = getActiveDir() === "rtl" ? "right" : "left";
  return (
    <>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        aria-label={label}
        onClick={() => setOpen(true)}
      >
        <ClockCounterClockwise className="size-5" aria-hidden="true" />
      </Button>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side={side} className="flex w-[min(320px,85vw)] flex-col p-0">
          <SheetHeader className="border-b border-border/40 p-3">
            <SheetTitle className="text-center">{label}</SheetTitle>
          </SheetHeader>
          <div className="min-h-0 flex-1 overflow-y-auto edge-fade-y px-2 pb-4">
            <SidebarChats active={open} onNavigate={() => setOpen(false)} />
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}
