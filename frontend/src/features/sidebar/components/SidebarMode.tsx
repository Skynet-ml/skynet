"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { motion } from "motion/react";
import { toast } from "react-toastify";

import {
  CONVERSATION_DELETED_EVENT,
  ConversationList,
  forkConversation,
  getConversation,
  listSharedChats,
  newChatHref,
  type SharedChatItem,
  useConversationStore,
  useGeneralistPanelStateOptional,
  workspaceKey,
} from "@/features/agent-panel";
import {
  ArrowCounterClockwise,
  CalendarBlank,
  CaretRight,
  ChartLineUp,
  ChatsCircle,
  Check,
  CheckCircle,
  Checks,
  CircleNotch,
  Clock,
  ClockCounterClockwise,
  Cloud,
  Desktop,
  DotsSixVertical,
  Envelope,
  Folder,
  Hourglass,
  ListBullets,
  NotePencil,
  Rows,
  SlidersHorizontal,
  TextT,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/shared/ui/primitives/sheet";
import {
  SIDEBAR_ROW_ACTIVE_CLASS,
  SIDEBAR_ROW_CLASS,
  SIDEBAR_ROW_HIT_CLASS,
  SIDEBAR_ROW_IDLE_CLASS,
} from "@/shared/ui/sidebar-row";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { chatToMarkdown } from "@/shared/lib/chat-export";
import { applyChatOrder, reorderChatIds } from "../lib/chat-order";
import {
  CHAT_GROUPS_COLLAPSED_KEY,
  readCollapsedGroups,
  toggleCollapsedGroup,
} from "../lib/collapsed-groups";
import {
  bucketChats,
  CHAT_ENVIRONMENT_ORDER,
  CHAT_GROUP_BYS,
  CHAT_STATUS_ORDER,
  chatStatus,
  type ChatEnvironment,
  type ChatGroupBy,
  type ChatStatus,
} from "../lib/chat-groups";
import { groupByWorkspace } from "../lib/workspace-groups";
import {
  GroupFilterMenu,
  SidebarGroupHeader,
  WorkspaceGroupHeader,
  type GroupFilter,
} from "./WorkspaceGroupHeader";
import type { SidebarMode } from "../lib/use-sidebar-mode";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { mergeChatActivity } from "@/shared/ui/sidebar-row-status";

const NO_IDS: ReadonlySet<string> = new Set();
// The fork keeps the turns before this user turn; no chat has that many, so it keeps them all.
const EVERY_USER_TURN = Number.MAX_SAFE_INTEGER;

type ChatSort = "updatedAt" | "createdAt" | "name" | "manual";
type ChatFilter = "all" | "unread";
/** How the Chats view shows its list; the browser keeps it between visits. */
interface ChatView {
  sort: ChatSort;
  filter: ChatFilter;
  groupBy: ChatGroupBy;
}
const DEFAULT_CHAT_VIEW: ChatView = { sort: "updatedAt", filter: "all", groupBy: "date" };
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
  folder?: ChatRow["workspace"] | null;
  status?: ChatStatus;
  environment?: ChatEnvironment;
}
const STATUS_ICONS: Record<ChatStatus, Icon> = {
  waiting: Hourglass,
  unread: Envelope,
  working: CircleNotch,
  done: CheckCircle,
};
const ENVIRONMENT_ICONS: Record<ChatEnvironment, Icon> = { local: Desktop, cloud: Cloud };
type MenuItem = React.ComponentType<{
  className?: string;
  disabled?: boolean;
  onSelect?: (event: Event) => void;
  children?: React.ReactNode;
}>;
type MenuSeparator = React.ComponentType<{ className?: string }>;
const MENU_LABEL_CLASS = "px-2 pb-0.5 pt-1 text-xs font-medium text-muted-foreground";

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
    return {
      sort: CHAT_SORTS.includes(raw.sort) ? raw.sort : "updatedAt",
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
 * Read the stored manual order of the chats.
 *
 * Returns:
 *   The stored chat ids, or an empty list when none is stored or it is not valid.
 */
function readChatOrder(): string[] {
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(CHAT_ORDER_KEY) ?? "[]");
    return Array.isArray(raw) ? raw.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

// The heading buttons of the Sessions list have the look of those of the optimizations list.
const HEADER_BUTTON_CLASS =
  "text-muted-foreground hover:text-foreground data-[state=open]:bg-sidebar-accent/50 data-[state=open]:text-foreground";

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
      className={cn(
        "flex gap-1 rounded-xl border border-sidebar-border/50 bg-muted/70 p-1",
        className,
      )}
    >
      {MODES.map(({ key, label, Icon }) => {
        const selected = mode === key;
        return (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-label={label()}
            // The setup tour's agent stop points here, as the Chats view opens the agent.
            data-setup={key === "chats" ? "agent" : undefined}
            onClick={() => onChange(key)}
            className={cn(
              "group relative flex min-h-[44px] flex-1 cursor-pointer items-center justify-center rounded-lg px-2 transition-colors duration-200 lg:min-h-8",
              "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              selected ? "text-primary-foreground" : "text-foreground/60 hover:text-foreground",
            )}
          >
            {selected && (
              <motion.span
                layoutId={thumbId}
                aria-hidden="true"
                className="absolute inset-0 rounded-lg bg-primary-fill shadow-[0_4px_14px_-6px] shadow-primary-fill/70"
                transition={{ type: "spring", stiffness: 520, damping: 38, mass: 0.8 }}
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
              <Icon className="size-4" aria-hidden="true" />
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

/**
 * The sidebar's Chats view: the agent chat history. A click opens the chat full screen.
 *
 * Args:
 *   active: Whether the view shows. The list loads only then.
 *   onNavigate: Called after a pick or a new chat, so a sheet can close.
 */
export function SidebarChats({ active, onNavigate }: { active: boolean; onNavigate?: () => void }) {
  const store = useConversationStore({ enabled: active, poll: true });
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

  const [view, setView] = React.useState<ChatView>(DEFAULT_CHAT_VIEW);
  // The stored view loads after the first paint, so server and client markup match.
  const [order, setOrder] = React.useState<string[]>([]);
  React.useEffect(() => {
    setView(readChatView());
    setOrder(readChatOrder());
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

  const { conversations, unreadIds, markSeen } = store;
  const rows = React.useMemo(() => {
    const shown =
      view.filter === "unread" ? conversations.filter((c) => unreadIds.has(c.id)) : conversations;
    if (view.sort === "name")
      return [...shown].sort((a, b) =>
        a.title.localeCompare(b.title, undefined, { sensitivity: "base", numeric: true }),
      );
    const time = (iso: string | null | undefined) => new Date(iso ?? 0).getTime() || 0;
    const field = view.sort === "createdAt" ? "createdAt" : "updatedAt";
    const byDate = [...shown].sort((a, b) => time(b[field]) - time(a[field]));
    return view.sort === "manual" ? applyChatOrder(byDate, order) : byDate;
  }, [conversations, unreadIds, view.filter, view.sort, order]);

  // "date" and "none" show one list; the other ways show one group for each value.
  const groups = React.useMemo((): readonly ChatGroup[] | null => {
    switch (view.groupBy) {
      case "folder":
        return groupByWorkspace(
          rows,
          (row) => (row.workspace ? workspaceKey(row.workspace) : null),
          (row) => new Date(row.updatedAt ?? 0).getTime() || 0,
        ).map((group) => ({
          // The key without a prefix keeps the project groups that a user closed before "Group by".
          key: group.key ?? "none",
          items: group.items,
          folder: group.items[0]?.workspace ?? null,
        }));
      case "status":
        return bucketChats(rows, CHAT_STATUS_ORDER, (row) =>
          chatStatus(row.id, chatActivity, unreadIds),
        ).map((bucket) => ({ key: `status:${bucket.key}`, items: bucket.items, status: bucket.key }));
      case "environment":
        return bucketChats(rows, CHAT_ENVIRONMENT_ORDER, (row) =>
          row.source === "hosted" ? "cloud" : "local",
        ).map((bucket) => ({
          key: `environment:${bucket.key}`,
          items: bucket.items,
          environment: bucket.key,
        }));
      default:
        return null;
    }
  }, [view.groupBy, rows, chatActivity, unreadIds]);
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

  const reorder = React.useCallback(
    (movedIds: string[]) => {
      const next = reorderChatIds(
        order,
        rows.map((row) => row.id),
        movedIds,
      );
      setOrder(next);
      try {
        window.localStorage.setItem(CHAT_ORDER_KEY, JSON.stringify(next));
      } catch {
        // A full or blocked storage keeps the order for this visit only.
      }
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

  const remove = React.useCallback(
    async (id: string) => {
      if (await deleteChat(id, store.remove))
        toast.success(msg("auto.features.agent.panel.components.conversationdrawer.deleted"));
    },
    [store],
  );

  const copy = React.useCallback(async (row: { id: string; title: string }) => {
    const detail = await getConversation(row.id);
    try {
      if (!detail) throw new Error("no chat");
      await navigator.clipboard.writeText(chatToMarkdown(detail.messages, "messages", row.title));
      toast.success(msg("agent.copy_chat.copied"));
    } catch {
      toast.error(msg("clipboard.copy_failed"));
    }
  }, []);

  // One fork at a time: a second click during the call would save a second fork.
  const forkingRef = React.useRef(false);
  const fork = React.useCallback(
    async (id: string) => {
      if (forkingRef.current) return;
      forkingRef.current = true;
      try {
        const forked = await forkConversation(id, EVERY_USER_TURN);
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
    [store, pick],
  );

  const newChatLabel = msg("auto.features.agent.panel.components.conversationdrawer.new_chat");
  const groupAndSortLabel = msg("sidebar.chats.group_and_sort");
  const unreadOnly = view.filter === "unread";
  const groupBys: ReadonlyArray<{ value: ChatGroupBy; label: string; icon: Icon }> = [
    { value: "date", label: msg("sidebar.chats.group_date"), icon: CalendarBlank },
    { value: "status", label: msg("sidebar.chats.group_status"), icon: CheckCircle },
    { value: "folder", label: msg("sidebar.chats.group_folder"), icon: Folder },
    { value: "environment", label: msg("sidebar.chats.group_environment"), icon: Desktop },
    { value: "none", label: msg("sidebar.chats.group_none"), icon: Rows },
  ];
  const sorts: ReadonlyArray<{ value: ChatSort; label: string; icon: Icon }> = [
    { value: "updatedAt", label: msg("sidebar.chats.sort_updated"), icon: Clock },
    { value: "createdAt", label: msg("sidebar.chats.sort_created"), icon: CalendarBlank },
    { value: "name", label: msg("sidebar.chats.sort_name"), icon: TextT },
    { value: "manual", label: msg("sidebar.chats.sort_manual"), icon: DotsSixVertical },
  ];
  const filters: ReadonlyArray<{ value: ChatFilter; label: string; icon: Icon }> = [
    { value: "all", label: msg("sidebar.chats.filter_all"), icon: ListBullets },
    { value: "unread", label: msg("sidebar.chats.filter_unreads"), icon: Envelope },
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
  const isDefaultView =
    view.groupBy === DEFAULT_CHAT_VIEW.groupBy &&
    view.sort === DEFAULT_CHAT_VIEW.sort &&
    view.filter === DEFAULT_CHAT_VIEW.filter;

  /**
   * Render the "Group and sort" options. The heading menu and the right-click
   * menu show the same flat list, as the Claude app does.
   */
  const viewMenuItems = (Item: MenuItem, Separator: MenuSeparator) => {
    const row = (
      key: string,
      IconOf: Icon,
      label: string,
      selected: boolean,
      onSelect: () => void,
    ) => (
      <Item key={key} className="text-[0.8125rem]" onSelect={onSelect}>
        <IconOf className="size-3.5 text-muted-foreground" aria-hidden="true" />
        <span className="flex-1">{label}</span>
        <Check
          className={cn("size-3.5 text-primary", !selected && "invisible")}
          aria-hidden="true"
        />
      </Item>
    );
    return (
      <>
        <div className={MENU_LABEL_CLASS}>{msg("sidebar.chats.group_by")}</div>
        {groupBys.map((o) =>
          row(`g-${o.value}`, o.icon, o.label, o.value === view.groupBy, () =>
            changeView({ groupBy: o.value }),
          ),
        )}
        <Separator />
        <div className={MENU_LABEL_CLASS}>{msg("sidebar.chats.sort_label")}</div>
        {sorts.map((o) =>
          row(`s-${o.value}`, o.icon, o.label, o.value === view.sort, () =>
            changeView({ sort: o.value }),
          ),
        )}
        <Separator />
        {filters.map((o) =>
          row(`f-${o.value}`, o.icon, o.label, o.value === view.filter, () =>
            changeView({ filter: o.value }),
          ),
        )}
        <Separator />
        <Item
          className="text-[0.8125rem]"
          disabled={unreadIds.size === 0}
          onSelect={() => {
            for (const id of unreadIds) markSeen(id);
          }}
        >
          <Checks className="size-3.5 text-muted-foreground" aria-hidden="true" />
          {msg("sidebar.chats.mark_all_read")}
        </Item>
        <Item
          className="text-[0.8125rem]"
          disabled={isDefaultView}
          onSelect={() => changeView(DEFAULT_CHAT_VIEW)}
        >
          <ArrowCounterClockwise className="size-3.5 text-muted-foreground" aria-hidden="true" />
          {msg("sidebar.chats.reset_defaults")}
        </Item>
      </>
    );
  };

  const list = (items: ChatRow[], flat: boolean, emptyTitle?: string) => (
    <ConversationList
      conversations={items}
      loading={flat ? false : store.loading}
      swapping={flat ? undefined : store.swapping}
      activeId={activeId}
      unreadIds={unreadIds}
      busyIds={chatActivity.busy}
      waitingIds={chatActivity.waiting}
      sortBy={view.sort === "createdAt" ? "createdAt" : "updatedAt"}
      onReorder={view.sort === "manual" ? reorder : undefined}
      emptyTitle={emptyTitle}
      emptyIcon={ChatsCircle}
      // Only "Group by date" with a date sort shows the date labels.
      flat={flat || view.groupBy !== "date" || view.sort === "name"}
      // The sidebar row shows only the title and the menu.
      hideWorkspace
      onPick={pick}
      onRename={store.rename}
      onCopy={copy}
      onFork={fork}
      onTogglePin={store.togglePin}
      onDelete={remove}
    />
  );

  const renderGroup = (group: ChatGroup) => {
    const open = !collapsed.has(group.key);
    const filter: GroupFilter = unreadGroups.has(group.key) ? "unread" : "all";
    const items =
      filter === "unread" ? group.items.filter((row) => unreadIds.has(row.id)) : group.items;
    const onFilterChange = (next: GroupFilter) => changeGroupFilter(group.key, next);
    let header: React.ReactNode;
    if (group.status) {
      header = (
        <SidebarGroupHeader
          icon={STATUS_ICONS[group.status]}
          label={statusLabels[group.status]}
          open={open}
          onToggle={() => toggleGroup(group.key)}
          actions={<GroupFilterMenu filter={filter} onChange={onFilterChange} />}
        />
      );
    } else if (group.environment) {
      header = (
        <SidebarGroupHeader
          icon={ENVIRONMENT_ICONS[group.environment]}
          label={environmentLabels[group.environment]}
          open={open}
          onToggle={() => toggleGroup(group.key)}
          actions={<GroupFilterMenu filter={filter} onChange={onFilterChange} />}
        />
      );
    } else {
      const workspace = group.folder ?? null;
      header = (
        <WorkspaceGroupHeader
          workspace={workspace}
          open={open}
          onToggle={() => toggleGroup(group.key)}
          onNew={() => {
            router.push(newChatHref(workspace));
            onNavigate?.();
          }}
          filter={filter}
          onFilterChange={onFilterChange}
        />
      );
    }
    return (
      <div key={group.key} className="mt-2 first:mt-0">
        {header}
        {open &&
          (items.length > 0 ? (
            list(items, true)
          ) : (
            <p className="px-3 py-1.5 text-xs text-muted-foreground/70">
              {msg("sidebar.chats.no_unreads")}
            </p>
          ))}
      </div>
    );
  };

  return (
    <>
      <div className="mt-2 flex items-center gap-0.5 ps-2 pe-0.5">
        <p className="flex-1 truncate text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
          {msg(unreadOnly ? "sidebar.chats.unreads" : "sidebar.chats.sessions")}
        </p>
        <DropdownMenu>
          <Tooltip>
            <TooltipTrigger asChild>
              <DropdownMenuTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  autoTooltip={false}
                  aria-label={groupAndSortLabel}
                  className={cn(HEADER_BUTTON_CLASS, !isDefaultView && "text-primary")}
                >
                  <SlidersHorizontal className="size-3.5" aria-hidden="true" />
                </Button>
              </DropdownMenuTrigger>
            </TooltipTrigger>
            <TooltipContent side="bottom">{groupAndSortLabel}</TooltipContent>
          </Tooltip>
          <DropdownMenuContent align="end" className="w-56">
            {viewMenuItems(DropdownMenuItem, DropdownMenuSeparator)}
          </DropdownMenuContent>
        </DropdownMenu>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              autoTooltip={false}
              aria-label={newChatLabel}
              onClick={() => {
                router.push("/chat?new=1");
                onNavigate?.();
              }}
              className={HEADER_BUTTON_CLASS}
            >
              <NotePencil className="size-3.5" aria-hidden="true" />
            </Button>
          </TooltipTrigger>
          <TooltipContent side="bottom">{newChatLabel}</TooltipContent>
        </Tooltip>
      </div>
      {/* A right-click on the list opens the same options, as in the Claude app.
          A row's own right-click menu stops this one. */}
      <ContextMenu>
        <ContextMenuTrigger asChild>
          {/* The space between the heading and the list is that of the optimizations list. */}
          <div className="pt-1">
            {groups && rows.length > 0 && !store.swapping
              ? groups.map(renderGroup)
              : list(rows, false, unreadOnly ? msg("sidebar.chats.no_unreads") : undefined)}
          </div>
        </ContextMenuTrigger>
        <ContextMenuContent className="w-56">
          {viewMenuItems(ContextMenuItem, ContextMenuSeparator)}
        </ContextMenuContent>
      </ContextMenu>
      <SharedChats active={active} onNavigate={onNavigate} />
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
      <p className="mt-4 truncate ps-2 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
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
                <span className="min-w-0 max-w-[40%] shrink truncate text-[0.625rem] text-muted-foreground/70">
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
          <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-4">
            <SidebarChats active={open} onNavigate={() => setOpen(false)} />
          </div>
        </SheetContent>
      </Sheet>
    </>
  );
}
