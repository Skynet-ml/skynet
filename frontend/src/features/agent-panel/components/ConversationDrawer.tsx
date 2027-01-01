"use client";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { EmptyState } from "@/shared/ui/empty-state";
import * as React from "react";
import { Reorder, useDragControls } from "motion/react";
import { toast } from "react-toastify";
import {
  Archive,
  ArrowsClockwise,
  CalendarDots,
  DotsThree,
  Envelope,
  EnvelopeOpen,
  FolderOpen,
  GitBranch,
  GitFork,
  GithubLogo,
  GitlabLogo,
  LinkSimple,
  PencilSimple,
  PushPin,
  PushPinSlash,
  Repeat,
  Trash,
  Warning,
} from "@/shared/ui/icons";

import { Input } from "@/shared/ui/primitives/input";
import { Popover as PopoverPrimitive } from "radix-ui";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ACTION_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { askBeforeDelete, behaviourBridge, DeleteChatDialog } from "@/features/desktop-behaviour";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { useHeavyChatNote } from "@/features/local-usage";
import { ChatHandoffItem } from "@/features/machine-handoff";
import { ChatPopOutItem } from "@/features/pop-out";
import {
  keepLongPress,
  SIDEBAR_ROW_ACTIVE_CLASS,
  SIDEBAR_ROW_CLASS,
  SIDEBAR_ROW_HIT_CLASS,
  SIDEBAR_ROW_RENAME_CLASS,
  SIDEBAR_ROW_IDLE_CLASS,
  SIDEBAR_ROW_MENU_CLASS,
  SIDEBAR_ROW_OPEN_CLASS,
  SIDEBAR_ROW_TRAILING_CLASS,
  SIDEBAR_ROW_TRAILING_HIDDEN_CLASS,
} from "@/shared/ui/sidebar-row";
import { chatRowStatus } from "@/shared/ui/sidebar-row-status";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { ChatRowDetails, type ChatRowValues } from "@/shared/ui/chat-row-details";
import { isMac } from "@/shared/hooks/use-is-mac";
import { parseChatRowLayout } from "@/shared/lib/chat-row-layout";
import { useDevicePrefs } from "@/shared/lib/device-prefs";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useStableHandlers } from "@/shared/lib/use-stable-handlers";
import { notifyCopied } from "@/shared/lib/notify";
import { cn } from "@/shared/lib/utils";
import { canOpenInEditor } from "@/shared/lib/desktop-editors";
import { openInEditor } from "@/shared/ui/agent/file-actions";
import { OpenInEditorItems } from "@/shared/ui/agent/open-in-editor-items";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import { formatMsg, msg } from "@/shared/lib/messages";
import { dayLabel, dayStart } from "@/shared/lib/day-label";
import { ConversationDrawerSkeleton, type ChatListShape } from "./ConversationDrawerSkeleton";
import { chatRowMarks } from "./chat-row-marks";
import { ClippedTitle, RevealTitle, TITLE_MAX_CHARS } from "./RevealTitle";

import { useChatDeleting } from "../hooks/use-chat-deleting";
import { isHostedConversation, type ConversationSummary } from "../lib/conversation-api";
import type { ChatWorkspace } from "../lib/chat-workspace";
import { workspaceFolder, workspaceFullName, workspaceShortName } from "../lib/chat-workspace";
import { menuSeparatorClass } from "@/shared/ui/primitives/menu-surface";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { MovableRow, RemovableRow, RowList, RowPresence } from "@/shared/ui/list-motion";

/** The date field a chat list sorts by. */
export type ConversationSortField = "updatedAt" | "createdAt";

/** The props of the chat list. */
export interface ConversationListProps {
  conversations: ConversationSummary[];
  loading: boolean;
  /** A Local/Web switch is in progress: show the skeleton, not the other side's chats. */
  swapping?: boolean;
  /** What the list last showed, so its skeleton draws the same headings and rows. */
  skeletonShape?: ChatListShape;
  activeId: string | null;
  unreadIds: ReadonlySet<string>;
  /** Conversations with a turn still streaming or waiting in the queue. */
  busyIds: ReadonlySet<string>;
  /** Conversations that wait for the user's answer or approval. */
  waitingIds?: ReadonlySet<string>;
  /** The date that orders the rows and names their day groups. */
  sortBy?: ConversationSortField;
  /**
   * Set when the user orders the rows by hand. The list then shows the rows in the given
   * order with no day groups, and a drag or Alt+Arrow moves a row inside its group.
   * It gets the ids of that group in their new order and the id of the moved row, one time
   * for each drag.
   */
  onReorder?: (ids: string[], movedId: string) => void;
  /** Show the rows with no day groups and no section labels, pinned rows first. */
  flat?: boolean;
  /** Hide each row's repository or folder name, as a group heading above the rows shows it. */
  hideWorkspace?: boolean;
  /** Hide the pin of the pinned rows, as a "Pinned" heading above the rows says it. */
  hidePin?: boolean;
  onPick: (id: string) => void;
  onRename: (id: string, title: string) => void;
  /** Mark the chat read (`read` true) or unread. */
  onToggleRead: (id: string, read: boolean) => void;
  /** Save a copy of the whole chat as a new chat. */
  onFork: (id: string) => void;
  /** Start a new chat in this chat's worktree; without it the rows do not offer it. */
  onNewOnBranch?: (workspace: ChatWorkspace) => void;
  onTogglePin: (id: string, pinned: boolean) => void;
  /** Write the title again from the latest messages. */
  onRegenerateTitle: (id: string) => void;
  onArchive: (id: string) => void;
  onDelete: (id: string) => void;
  /** More rows for a chat's menu, above the usual ones. `close` closes the menu. */
  menuItems?: (row: ConversationSummary, close: () => void) => React.ReactNode;
  /** A short text at the end of a row, in the place of its repository or folder name. */
  detail?: (row: ConversationSummary) => string | null;
}

interface ConversationGroup {
  key: string;
  label: string;
  rows: ConversationSummary[];
}

// Pinned, then Today, Yesterday and one group for each older calendar date,
// as the Codex chat list does.
export function groupConversationsByRecency(
  rows: ConversationSummary[],
  sortBy: ConversationSortField,
  manual: boolean,
): ConversationGroup[] {
  const pinned: ConversationSummary[] = [];
  const dated = new Map<string, ConversationGroup>();

  for (const row of rows) {
    if (row.pinned) {
      pinned.push(row);
      continue;
    }
    if (manual) {
      const group = dated.get("manual") ?? { key: "manual", label: "", rows: [] };
      group.rows.push(row);
      dated.set("manual", group);
      continue;
    }
    const updated = new Date(row[sortBy] ?? 0);
    let key = "unknown";
    let label = msg("auto.features.agent.panel.components.conversationdrawer.section_unknown_date");
    if (!Number.isNaN(updated.getTime())) {
      key = String(dayStart(updated));
      label = dayLabel(updated);
    }
    const group = dated.get(key) ?? { key, label, rows: [] };
    group.rows.push(row);
    dated.set(key, group);
  }

  const groups: ConversationGroup[] = [];
  if (pinned.length > 0) {
    groups.push({
      key: "pinned",
      label: msg("auto.features.agent.panel.components.conversationdrawer.section_pinned"),
      rows: pinned,
    });
  }
  groups.push(...dated.values());
  return groups;
}

/**
 * The grouped chat history (pinned, then by date), with its loading and empty states.
 * The sidebar's Chats view shows it.
 */
export function ConversationList({
  conversations,
  loading,
  swapping = false,
  skeletonShape,
  activeId,
  unreadIds,
  busyIds,
  waitingIds,
  sortBy = "updatedAt",
  onReorder: reorder,
  flat = false,
  hideWorkspace = false,
  hidePin = false,
  onPick,
  onRename,
  onToggleRead,
  onFork,
  onNewOnBranch,
  onTogglePin,
  onRegenerateTitle,
  onArchive,
  onDelete,
  menuItems,
  detail,
}: ConversationListProps) {
  const mayOrder = usePairedMay("POST /local/engine/v1/organise/setOrder");
  const onReorder = mayOrder ? reorder : undefined;
  // What a screen reader hears after a keyboard move.
  const [moveStatus, setMoveStatus] = React.useState("");
  const [renaming, setRenaming] = React.useState<ConversationSummary | null>(null);
  const [deleting, setDeleting] = React.useState<ConversationSummary | null>(null);
  // It stays while the dialog fades out.
  const [deletingTitle, setDeletingTitle] = React.useState("");
  // Only a deleted chat fades out: a search, a pin or a new date moves rows at once.
  const [removed, setRemoved] = React.useState<string | null>(null);
  const remove = (id: string) => {
    setRemoved(id);
    onDelete(id);
  };
  const gone = (id: string | undefined) => id !== undefined && id === removed;

  const groups = React.useMemo(
    () => groupConversationsByRecency(conversations, sortBy, Boolean(onReorder) || flat),
    [conversations, sortBy, onReorder, flat],
  );
  // The list takes a drag at its drop, and not for each row on the way.
  const [drag, setDrag] = React.useState<{ id: string; ids: string[] } | null>(null);
  /** The ids of a group, in the order of the open drag when the dragged row is in it. */
  const dragOrder = (ids: string[]) =>
    drag && ids.includes(drag.id)
      ? [
          ...ids.filter((id) => !drag.ids.includes(id)),
          ...drag.ids.filter((id) => ids.includes(id)),
        ]
      : ids;
  const actions = useStableHandlers<RowActions>({
    dragStart: (id) => setDrag({ id, ids: [] }),
    dragEnd: (id) => {
      const ids =
        groups.find((g) => g.rows.some((row) => row.id === id))?.rows.map((row) => row.id) ?? [];
      const next = dragOrder(ids);
      setDrag(null);
      if (next.some((other, index) => other !== ids[index])) onReorder?.(next, id);
    },
    move: (id, delta) => {
      const ids =
        groups.find((g) => g.rows.some((row) => row.id === id))?.rows.map((row) => row.id) ?? [];
      const from = ids.indexOf(id);
      const to = from + delta;
      if (!onReorder || to < 0 || to >= ids.length) return;
      const next = [...ids];
      next[from] = ids[to]!;
      next[to] = id;
      onReorder(next, id);
      setMoveStatus(
        formatMsg("sidebar.chats.moved_position", { position: to + 1, count: ids.length }),
      );
    },
    pick: (id) => onPick(id),
    togglePin: (id, pinned) => onTogglePin(id, pinned),
    renameStart: (row) => setRenaming(row),
    renameEnd: (row, title) => {
      if (title && title !== row.title) onRename(row.id, title);
      setRenaming(null);
    },
    toggleRead: (id, read) => onToggleRead(id, read),
    fork: (id) => onFork(id),
    newOnBranch: (workspace) => onNewOnBranch?.(workspace),
    regenerateTitle: (id) => onRegenerateTitle(id),
    archive: (id) => onArchive(id),
    remove: (row) =>
      askBeforeDelete(
        () => {
          setDeleting(row);
          setDeletingTitle(
            row.title || msg("auto.features.agent.panel.components.conversationdrawer.untitled"),
          );
        },
        () => remove(row.id),
      ),
  });

  const skeleton = swapping || (loading && conversations.length === 0);
  // A chat that leaves the list (deleted, filtered out, or behind the skeleton)
  // drops its open dialog, so the dialog does not come back with the row.
  const listed = (target: ConversationSummary | null) =>
    !target || (!skeleton && conversations.some((c) => c.id === target.id));
  if (!listed(renaming)) setRenaming(null);
  if (!listed(deleting)) setDeleting(null);

  if (skeleton) return <ConversationDrawerSkeleton shape={skeletonShape} />;
  if (conversations.length === 0) {
    return (
      <EmptyState
        variant="list"
        title={msg("auto.features.agent.panel.components.conversationdrawer.empty")}
      />
    );
  }
  const question = {
    open: deleting !== null,
    onOpenChange: (open: boolean) => {
      if (!open) setDeleting(null);
    },
    onConfirm: () => {
      if (deleting) remove(deleting.id);
      setDeleting(null);
    },
  };
  return (
    <div className="swap-in">
      <RowPresence gone={gone}>
        {groups.map((group) => {
          const byId = new Map(group.rows.map((row) => [row.id, row]));
          const ids = dragOrder([...byId.keys()]);
          const rows = ids.map((id) => byId.get(id)!).map((row) => (
            <ConversationRow
              key={row.id}
              row={row}
              active={row.id === activeId}
              unread={unreadIds.has(row.id)}
              busy={busyIds.has(row.id)}
              waiting={waitingIds?.has(row.id) ?? false}
              hideWorkspace={hideWorkspace}
              hidePin={hidePin}
              movable={Boolean(onReorder)}
              renaming={renaming?.id === row.id}
              actions={actions}
              menuItems={menuItems}
              detail={detail?.(row) ?? null}
            />
          ));
          return (
            <RemovableRow
              as="div"
              key={group.key}
              // The last row of a date takes the heading with it.
              rowId={ids.length === 1 ? ids[0] : undefined}
              // The group holds the 2px margin of its last row (flow-root) and gives it back,
              // so the margin does not come back as a jump when a row leaves the list.
              className="mt-2 flow-root first:mt-0 lg:-mb-0.5"
            >
              {group.label && !flat && (
                <div className="flex items-center gap-1.5 px-2 py-1.5 text-[0.75rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
                  {group.key === "pinned" ? (
                    <PushPin className="size-3.5 shrink-0" aria-hidden="true" />
                  ) : (
                    <CalendarDots className="size-3.5 shrink-0" aria-hidden="true" />
                  )}
                  {group.label}
                </div>
              )}
              {onReorder ? (
                <Reorder.Group axis="y" values={ids} onReorder={(next) => setDrag((now) => now && { ...now, ids: next })}>
                  <RowPresence gone={gone}>{rows}</RowPresence>
                </Reorder.Group>
              ) : (
                <RowList gone={gone}>{rows}</RowList>
              )}
            </RemovableRow>
          );
        })}
      </RowPresence>
      {onReorder && (
        <div role="status" aria-live="polite" className="sr-only">
          {moveStatus}
        </div>
      )}
      {behaviourBridge() ? (
        <DeleteChatDialog {...question} title={deletingTitle} />
      ) : (
        <ConfirmDialog
          {...question}
          variant="danger"
          title={msg("auto.features.agent.panel.components.conversationdrawer.delete_title")}
          description={msg("auto.features.agent.panel.components.conversationdrawer.delete_body")}
          confirmLabel={msg("auto.features.agent.panel.components.conversationdrawer.delete")}
          cancelLabel={msg("auto.features.agent.panel.components.conversationdrawer.cancel")}
        />
      )}
    </div>
  );
}

// Each live state's accessible name, read when the row renders so the locale is current.
const STATUS_LABEL = {
  question: () => msg("sidebar.chats.waiting_indicator"),
  working: () => msg("agent.parallel.busy_indicator"),
  unread: () =>
    msg("auto.features.agent.panel.components.conversationdrawer.unread_indicator"),
} as const;

interface RowProps {
  row: ConversationSummary;
  active: boolean;
  unread: boolean;
  busy: boolean;
  /** The chat waits for the user's answer or approval. */
  waiting: boolean;
  /** Hide the repository or folder name. */
  hideWorkspace: boolean;
  /** Hide the pin of a pinned chat. */
  hidePin: boolean;
  /** The user can move the row. */
  movable: boolean;
  /** The row shows its title in a text field. */
  renaming: boolean;
  /** One stable object for all rows, so a row draws again only when it changes. */
  actions: RowActions;
  menuItems: ConversationListProps["menuItems"];
  detail: string | null;
}

interface RowActions extends Record<string, (...args: never[]) => void> {
  /** Called with -1 (up) or 1 (down). */
  move: (id: string, delta: number) => void;
  dragStart: (id: string) => void;
  dragEnd: (id: string) => void;
  pick: (id: string) => void;
  togglePin: (id: string, pinned: boolean) => void;
  renameStart: (row: ConversationSummary) => void;
  /** Called with the trimmed new title, or null when the user cancels. */
  renameEnd: (row: ConversationSummary, title: string | null) => void;
  toggleRead: (id: string, read: boolean) => void;
  fork: (id: string) => void;
  newOnBranch: (workspace: ChatWorkspace) => void;
  regenerateTitle: (id: string) => void;
  archive: (id: string) => void;
  remove: (row: ConversationSummary) => void;
}

/** The folder that a code editor can open for a chat, or null when there is none here. */
export function editorFolder(workspace: ChatWorkspace | null | undefined): string | null {
  if (workspace?.provider !== "local" || !canOpenInEditor()) return null;
  return workspaceFolder(workspace) || null;
}

/** Copy the address that opens a chat. */
export function copyChatLink(id: string) {
  navigator.clipboard
    .writeText(`${window.location.origin}/chat?chat=${encodeURIComponent(id)}`)
    .then(notifyCopied, () => toast.error(msg("clipboard.copy_failed")));
}

/** Where "Open in" shows a chat's workspace, or null when it has none to show. */
function openTarget(
  workspace: ChatWorkspace | null | undefined,
): { label: string; icon: React.ComponentType<{ className?: string }>; open: () => void } | null {
  if (!workspace) return null;
  if (workspace.provider === "local") {
    const reveal = typeof window === "undefined" ? undefined : window.skynetDesktop?.revealFolder;
    const folder = workspaceFolder(workspace);
    if (!reveal || !folder) return null;
    return {
      label: msg(isMac() ? "sidebar.chats.open_in_finder" : "sidebar.chats.show_in_folder"),
      icon: FolderOpen,
      open: () =>
        void reveal(folder)
          .catch(() => false)
          .then((ok) => {
            if (!ok) toast.error(msg("shared.agent.open_file_failed", { path: folder }));
          }),
    };
  }
  if (!workspace.repository) return null;
  const github = workspace.provider === "github";
  const url = `https://${github ? "github.com" : "gitlab.com"}/${workspace.repository}`;
  return {
    label: msg(github ? "sidebar.chats.open_in_github" : "sidebar.chats.open_in_gitlab"),
    icon: github ? GithubLogo : GitlabLogo,
    open: () => void window.open(url, "_blank", "noopener,noreferrer"),
  };
}

/**
 * The text field that takes the place of a chat row while the user renames the chat.
 * Enter or a click outside saves; Escape cancels.
 *
 * Args:
 *   title: The chat's title before the rename.
 *   onEnd: Called one time, with the trimmed text, or null on Escape.
 */
function RenameField({ title, onEnd }: { title: string; onEnd: (title: string | null) => void }) {
  const [draft, setDraft] = React.useState(title);
  const inputRef = React.useRef<HTMLInputElement>(null);
  // Enter ends the rename, which removes the field; that blur must not end it again.
  const ended = React.useRef(false);
  const end = (value: string | null) => {
    if (ended.current) return;
    ended.current = true;
    onEnd(value);
  };
  React.useEffect(() => {
    inputRef.current?.focus();
    inputRef.current?.select();
  }, []);
  return (
    // Keep the browser's own menu, which has Paste: the list's menu would take its place.
    <div className={SIDEBAR_ROW_RENAME_CLASS} onContextMenu={(e) => e.stopPropagation()}>
      <Input
        ref={inputRef}
        type="text"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            end(draft.trim());
          }
          if (e.key === "Escape") end(null);
        }}
        onBlur={() => end(draft.trim())}
        maxLength={TITLE_MAX_CHARS}
        aria-label={msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
        className="h-7 px-2 text-[0.6875rem] font-medium"
        dir="auto"
      />
    </div>
  );
}

const ConversationRow = React.memo(function ConversationRow({
  row,
  active,
  unread,
  busy,
  waiting,
  hideWorkspace,
  hidePin,
  movable,
  renaming,
  actions,
  menuItems,
  detail,
}: RowProps) {
  const mayChange = usePairedMay("PATCH /agent/conversations/{id}");
  const { pick: onPick, togglePin: onTogglePin } = actions;
  const onMove = movable ? (delta: number) => actions.move(row.id, delta) : undefined;
  const onRenameStart = () => actions.renameStart(row);
  const onRenameEnd = (title: string | null) => actions.renameEnd(row, title);
  const onToggleRead = (read: boolean) => actions.toggleRead(row.id, read);
  const onFork = () => actions.fork(row.id);
  const worktree = row.workspace;
  const onDelete = () => actions.remove(row);
  const [menuOpen, setMenuOpen] = React.useState(false);
  // A right-click opens the same menu at the pointer; the dots button opens it under itself.
  const [menuAtPointer, setMenuAtPointer] = React.useState(false);
  const pointer = React.useRef({ getBoundingClientRect: () => new DOMRect() });
  const openMenu = (open: boolean) => {
    setMenuOpen(open);
    // Only the dots button opens it here. A close keeps the place, so the menu fades where it is.
    if (open) setMenuAtPointer(false);
  };
  const controls = useDragControls();
  // A drag that ends on the row also sends a click; that click must not open the chat.
  const dragged = React.useRef(false);
  const showUnread = unread && !active;
  const status = chatRowStatus({ question: waiting, busy, unread, active });
  const deleting = useChatDeleting(row.id);
  const heavy = useHeavyChatNote(row.id);
  // A quiet dot, and only when nothing else about the chat needs the row's end.
  const statusMark = status ? (
    <SidebarRowStatusMark status={status} label={STATUS_LABEL[status]()} />
  ) : row.schedule === "needs_user" ? (
    <SidebarRowStatusMark status="question" label={msg("chat_schedule.mark_needs_user")} />
  ) : row.schedule ? (
    <Repeat
      role="img"
      aria-label={msg("sidebar.automated")}
      className="size-3.5 text-muted-foreground"
    />
  ) : row.backgroundRunning ? (
    <SidebarRowStatusMark
      status={null}
      label={msg("sidebar.chats.background_indicator")}
      color="var(--muted-foreground)"
    />
  ) : null;
  // The dimmed row already shows a short delete.
  const mark = deleting ? (
    <Spinner name="chat-delete" idle={statusMark} className="size-3.5" />
  ) : (
    statusMark
  );
  const target = openTarget(row.workspace);
  const editable = editorFolder(row.workspace);
  const title =
    row.title || msg("auto.features.agent.panel.components.conversationdrawer.untitled");

  // The rename field takes the place of the title, so the title mounts again after a rename.
  // It starts from the title of before the rename, so a changed title shows part by part.
  const [wasRenaming, setWasRenaming] = React.useState(renaming);
  const [titleBeforeRename, setTitleBeforeRename] = React.useState<string>();
  if (renaming !== wasRenaming) {
    setWasRenaming(renaming);
    if (renaming) setTitleBeforeRename(title);
  }
  const layout = parseChatRowLayout(useDevicePrefs().chatRowLayout);
  const facts: ChatRowValues = {
    ...(row.workspace &&
      !hideWorkspace &&
      !detail && {
        project: workspaceShortName(row.workspace),
        projectFull: workspaceFullName(row.workspace),
      }),
    branch: row.workspace?.worktreeBranch ?? row.workspace?.branch,
    place: msg(
      isLocalMode() && !isHostedConversation(row.id)
        ? "sidebar.chats.env_local"
        : "sidebar.chats.env_cloud",
    ),
    time: formatRelativeTime(row.updatedAt),
    ...chatRowMarks(row),
    pin: row.pinned && !hidePin,
  };
  const body = renaming ? (
    <RenameField title={row.title} onEnd={onRenameEnd} />
  ) : (
    // The same box, type and spacing as an optimization row, so the two lists line up.
    <div
      data-thread-item
      className={cn(
        SIDEBAR_ROW_CLASS,
        active
          ? SIDEBAR_ROW_ACTIVE_CLASS
          : cn(
              menuOpen ? SIDEBAR_ROW_OPEN_CLASS : SIDEBAR_ROW_IDLE_CLASS,
              showUnread ? "text-foreground" : "text-muted-foreground",
            ),
        deleting && "opacity-60",
      )}
      // The row waits for the server: it dims and takes no press.
      inert={deleting}
      onContextMenu={(e) => {
        // React also sends a right-click in the portaled menu here.
        if (!e.currentTarget.contains(e.target as Node)) return;
        e.preventDefault();
        const point = new DOMRect(e.clientX, e.clientY, 0, 0);
        pointer.current = { getBoundingClientRect: () => point };
        setMenuAtPointer(true);
        setMenuOpen(true);
      }}
    >
      <button
        type="button"
        onClick={() => {
          if (!dragged.current) onPick(row.id);
        }}
        onPointerDown={onMove ? (e) => controls.start(e) : undefined}
        onKeyDown={
          onMove
            ? (e) => {
                if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
                e.preventDefault();
                onMove(e.key === "ArrowUp" ? -1 : 1);
              }
            : undefined
        }
        aria-current={active ? "page" : undefined}
        className={cn(SIDEBAR_ROW_HIT_CLASS, "cursor-pointer pe-9 focus-visible:outline-none")}
      >
        {mark && (
          // Touch keeps the menu button at the row's end, so the status mark leads the title there.
          <span className="hidden shrink-0 any-pointer-coarse:inline-flex">
            {mark}
          </span>
        )}
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="flex min-w-0 items-center gap-2">
            {/* The sidebar row title has the normal weight and a 24px line, as the Claude app's. */}
            <ClippedTitle title={title} className="font-normal leading-6">
              <RevealTitle text={title} from={titleBeforeRename} />
            </ClippedTitle>
            {detail && (
              <span
                className="max-w-[40%] shrink-0 truncate text-[0.75rem] text-muted-foreground"
                dir="auto"
              >
                {detail}
              </span>
            )}
            {heavy && (
              <span role="img" aria-label={heavy} title={heavy} className="shrink-0 text-[var(--warning)]">
                <Warning className="size-3" aria-hidden="true" />
              </span>
            )}
            <ChatRowDetails layout={layout} at="beside" values={facts} />
          </span>
          <ChatRowDetails layout={layout} at="below" values={facts} />
        </span>
      </button>
      {mark && (
        // As in the Claude app, the live mark holds the row's end and gives way to the menu button.
        <span
          className={cn(
            SIDEBAR_ROW_TRAILING_CLASS,
            "pointer-events-none absolute end-1 top-1/2 size-6 -translate-y-1/2 justify-center",
            (active || menuOpen) && !deleting && SIDEBAR_ROW_TRAILING_HIDDEN_CLASS,
          )}
        >
          {mark}
        </span>
      )}
      <PopoverPrimitive.Root open={menuOpen} onOpenChange={openMenu}>
        {menuAtPointer && <PopoverPrimitive.Anchor virtualRef={pointer} />}
        <PopoverPrimitive.Trigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            onClick={(e) => {
              e.stopPropagation();
            }}
            className={cn(SIDEBAR_ROW_MENU_CLASS, active && "scale-100 opacity-100")}
            autoTooltip={false}
            aria-label={msg("auto.features.agent.panel.components.conversationdrawer.row_menu")}
          >
            <DotsThree
              className={cn(
                "size-3.5 transition-colors duration-150 motion-reduce:transition-none",
                menuOpen && "text-foreground",
              )}
              aria-hidden="true"
            />
          </Button>
        </PopoverPrimitive.Trigger>
        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Content
            align={menuAtPointer ? "start" : "end"}
            side="bottom"
            sideOffset={menuAtPointer ? 2 : 6}
            collisionPadding={8}
            className={COMPACT_POPOVER_PANEL_CLASS}
            onKeyDown={moveByMenuKeys}
            onClick={(e) => e.stopPropagation()}
          >
            <SlidingHighlight />
            {menuItems && (
              <>
                {menuItems(row, () => setMenuOpen(false))}
                <div role="separator" className={menuSeparatorClass} />
              </>
            )}
            {target && !editable && (
              <PopoverPrimitive.Close asChild>
                <button type="button" onClick={target.open} className={COMPACT_POPOVER_ITEM_CLASS}>
                  <target.icon className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                  <span className="flex-1 text-start">{target.label}</span>
                </button>
              </PopoverPrimitive.Close>
            )}
            {editable && (
              <OpenInEditorItems
                menu="popover"
                onOpen={(editor) => {
                  openInEditor(editable, null, null, editor);
                  setMenuOpen(false);
                }}
                onShowInFiles={target?.open}
              />
            )}
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                disabled={!mayChange}
                onClick={() => onTogglePin(row.id, !row.pinned)}
                className={COMPACT_POPOVER_ACTION_CLASS}
              >
                {row.pinned ? (
                  <PushPinSlash className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                ) : (
                  <PushPin className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                )}
                <span className="flex-1 text-start">
                  {row.pinned
                    ? msg("auto.features.agent.panel.components.conversationdrawer.unpin")
                    : msg("auto.features.agent.panel.components.conversationdrawer.pin")}
                </span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              {/* A chat that works or waits for an answer changes its own read state. */}
              <button
                type="button"
                disabled={busy || waiting || !mayChange}
                onClick={() => onToggleRead(unread)}
                className={COMPACT_POPOVER_ACTION_CLASS}
              >
                {unread ? (
                  <EnvelopeOpen className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                ) : (
                  <Envelope className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                )}
                <span className="flex-1 text-start">
                  {msg(unread ? "sidebar.chats.mark_read" : "sidebar.chats.mark_unread")}
                </span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                disabled={!mayChange}
                onClick={onRenameStart}
                className={COMPACT_POPOVER_ACTION_CLASS}
              >
                <PencilSimple className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">
                  {msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
                </span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                disabled={!mayChange}
                onClick={() => actions.regenerateTitle(row.id)}
                className={COMPACT_POPOVER_ACTION_CLASS}
              >
                <ArrowsClockwise className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("sidebar.chats.regenerate_title")}</span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                disabled={!mayChange}
                onClick={onFork}
                className={COMPACT_POPOVER_ACTION_CLASS}
              >
                <GitFork className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("agent.fork.label")}</span>
              </button>
            </PopoverPrimitive.Close>
            {worktree?.worktreePath && worktree.worktreeBranch && (
              <PopoverPrimitive.Close asChild>
                <button
                  type="button"
                  disabled={!mayChange}
                  onClick={() => actions.newOnBranch(worktree)}
                  className={COMPACT_POPOVER_ACTION_CLASS}
                >
                  <GitBranch className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                  <span className="min-w-0 flex-1 truncate text-start">
                    {formatMsg("agent.worktree.new_chat_on", {
                      branch: `\u2066${worktree.worktreeBranch}\u2069`,
                    })}
                  </span>
                </button>
              </PopoverPrimitive.Close>
            )}
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                onClick={() => copyChatLink(row.id)}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <LinkSimple className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("sidebar.chats.copy_link")}</span>
              </button>
            </PopoverPrimitive.Close>
            <ChatPopOutItem chat={row.id} />
            <ChatHandoffItem chat={row.id} />
            <div role="separator" className={menuSeparatorClass} />
            <PopoverPrimitive.Close asChild>
              {/* The reply of a chat that works would bring it back at once. */}
              <button
                type="button"
                disabled={busy || waiting || !mayChange}
                onClick={() => actions.archive(row.id)}
                className={COMPACT_POPOVER_ACTION_CLASS}
              >
                <Archive className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("sidebar.chats.archive")}</span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                disabled={!mayChange}
                onClick={onDelete}
                className={cn(
                  COMPACT_POPOVER_ACTION_CLASS,
                  "text-destructive hover:bg-destructive/10 focus-visible:bg-destructive/10",
                )}
              >
                <Trash
                  className={cn(COMPACT_POPOVER_ICON_CLASS, "text-destructive")}
                  aria-hidden="true"
                />
                <span className="flex-1 text-start">
                  {msg("auto.features.agent.panel.components.conversationdrawer.delete")}
                </span>
              </button>
            </PopoverPrimitive.Close>
          </PopoverPrimitive.Content>
        </PopoverPrimitive.Portal>
      </PopoverPrimitive.Root>
    </div>
  );
  if (!onMove)
    return (
      <RemovableRow
        rowId={row.id}
        className="group/row relative"
        onPointerDown={keepLongPress}
      >
        {body}
      </RemovableRow>
    );
  return (
    <MovableRow
      rowId={row.id}
      value={row.id}
      dragListener={false}
      dragControls={controls}
      onPointerDown={keepLongPress}
      onDragStart={() => {
        dragged.current = true;
        actions.dragStart(row.id);
      }}
      onDragEnd={() => {
        actions.dragEnd(row.id);
        window.setTimeout(() => {
          dragged.current = false;
        }, 0);
      }}
      className="group/row relative select-none"
    >
      {body}
    </MovableRow>
  );
});
