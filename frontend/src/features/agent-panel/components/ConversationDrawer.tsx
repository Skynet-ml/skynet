"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import * as React from "react";
import { Reorder, useDragControls } from "motion/react";
import {
  CalendarBlank,
  Copy,
  DotsThree,
  GitFork,
  PencilSimple,
  PushPin,
  Trash,
} from "@/shared/ui/icons";

import { Input } from "@/shared/ui/primitives/input";
import { Popover as PopoverPrimitive } from "radix-ui";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
} from "@/shared/ui/compact-popover-menu";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import {
  SIDEBAR_ROW_ACTIVE_CLASS,
  SIDEBAR_ROW_CLASS,
  SIDEBAR_ROW_HIT_CLASS,
  SIDEBAR_ROW_IDLE_CLASS,
  SIDEBAR_ROW_MENU_CLASS,
  SIDEBAR_ROW_OPEN_CLASS,
} from "@/shared/ui/sidebar-row";
import { chatRowStatus } from "@/shared/ui/sidebar-row-status";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { ConversationDrawerSkeleton } from "./ConversationDrawerSkeleton";
import { RevealTitle, TITLE_MAX_CHARS } from "./RevealTitle";

import type { ConversationSummary } from "../lib/conversation-api";
import { workspaceFullName, workspaceShortName } from "../lib/chat-workspace";

/** The date field a chat list sorts by. */
export type ConversationSortField = "updatedAt" | "createdAt";

/** The props of the chat list. */
export interface ConversationListProps {
  conversations: ConversationSummary[];
  loading: boolean;
  /** A Local/Web switch is in progress: show the skeleton, not the other side's chats. */
  swapping?: boolean;
  activeId: string | null;
  unreadIds: ReadonlySet<string>;
  /** Conversations with a turn still streaming or waiting in the queue. */
  busyIds: ReadonlySet<string>;
  /** Conversations that wait for the user's answer or approval. */
  waitingIds?: ReadonlySet<string>;
  /** The date that orders the rows and names their day groups. */
  sortBy?: ConversationSortField;
  /** The empty-state title; the default says that no chat exists. */
  emptyTitle?: string;
  /** An icon for the empty state. With one, the empty state matches the sidebar's optimizations list. */
  emptyIcon?: React.ComponentType<{ className?: string }>;
  /**
   * Set when the user orders the rows by hand. The list then shows the rows in the given
   * order with no day groups, and a drag or Alt+Arrow moves a row inside its group.
   * It gets the ids of that group in their new order.
   */
  onReorder?: (ids: string[]) => void;
  /** Show the rows with no day groups and no section labels, pinned rows first. */
  flat?: boolean;
  /** Hide each row's repository or folder name, as a group heading above the rows shows it. */
  hideWorkspace?: boolean;
  onPick: (id: string) => void;
  onRename: (id: string, title: string) => void;
  /** Copy the chat to the clipboard. */
  onCopy: (row: ConversationSummary) => void;
  /** Save a copy of the whole chat as a new chat. */
  onFork: (id: string) => void;
  onTogglePin: (id: string, pinned: boolean) => void;
  onDelete: (id: string) => void;
}

interface ConversationGroup {
  key: string;
  label: string;
  rows: ConversationSummary[];
}

const DAY_MS = 86_400_000;

function dayStart(date: Date): number {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

// Pinned, then Today, Yesterday and one group for each older calendar date,
// as the Codex chat list does.
function groupConversationsByRecency(
  rows: ConversationSummary[],
  sortBy: ConversationSortField,
  manual: boolean,
): ConversationGroup[] {
  const pinned: ConversationSummary[] = [];
  const dated = new Map<string, ConversationGroup>();
  const today = dayStart(new Date());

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
      const day = dayStart(updated);
      key = String(day);
      label =
        day >= today
          ? msg("auto.features.agent.panel.components.conversationdrawer.section_today")
          : day >= today - DAY_MS
            ? msg("auto.features.agent.panel.components.conversationdrawer.section_yesterday")
            : updated.toLocaleDateString(getActiveIntlLocale(), {
                day: "numeric",
                month: "short",
                year: "numeric",
              });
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
  activeId,
  unreadIds,
  busyIds,
  waitingIds,
  sortBy = "updatedAt",
  emptyTitle,
  emptyIcon,
  onReorder,
  flat = false,
  hideWorkspace = false,
  onPick,
  onRename,
  onCopy,
  onFork,
  onTogglePin,
  onDelete,
}: ConversationListProps) {
  // What a screen reader hears after a keyboard move.
  const [moveStatus, setMoveStatus] = React.useState("");
  const [renaming, setRenaming] = React.useState<ConversationSummary | null>(null);
  const [deleting, setDeleting] = React.useState<ConversationSummary | null>(null);

  const skeleton = swapping || (loading && conversations.length === 0);
  // A chat that leaves the list (deleted, filtered out, or behind the skeleton)
  // drops its open dialog, so the dialog does not come back with the row.
  const listed = (target: ConversationSummary | null) =>
    !target || (!skeleton && conversations.some((c) => c.id === target.id));
  if (!listed(renaming)) setRenaming(null);
  if (!listed(deleting)) setDeleting(null);

  if (skeleton) return <ConversationDrawerSkeleton />;
  if (conversations.length === 0) {
    return (
      <EmptyState
        {...(emptyIcon
          ? {
              icon: emptyIcon,
              iconWrap: "tile" as const,
              className: "px-1 py-10 [&_p]:text-balance",
            }
          : { variant: "list" as const })}
        title={emptyTitle ?? msg("auto.features.agent.panel.components.conversationdrawer.empty")}
      />
    );
  }
  return (
    <div className="swap-in">
      {groupConversationsByRecency(conversations, sortBy, Boolean(onReorder) || flat).map((group) => {
        const ids = group.rows.map((row) => row.id);
        const move = (id: string, delta: number) => {
          const from = ids.indexOf(id);
          const to = from + delta;
          if (!onReorder || to < 0 || to >= ids.length) return;
          const next = [...ids];
          next[from] = ids[to]!;
          next[to] = id;
          onReorder(next);
          setMoveStatus(
            formatMsg("sidebar.chats.moved_position", { position: to + 1, count: ids.length }),
          );
        };
        const rows = group.rows.map((row) => (
          <ConversationRow
            key={row.id}
            row={row}
            active={row.id === activeId}
            unread={unreadIds.has(row.id)}
            busy={busyIds.has(row.id)}
            waiting={waitingIds?.has(row.id) ?? false}
            hideWorkspace={hideWorkspace}
            onMove={onReorder ? (delta) => move(row.id, delta) : undefined}
            onPick={onPick}
            onTogglePin={onTogglePin}
            renaming={renaming?.id === row.id}
            onRenameStart={() => setRenaming(row)}
            onRenameEnd={(title) => {
              if (title && title !== row.title) onRename(row.id, title);
              setRenaming(null);
            }}
            onCopy={() => onCopy(row)}
            onFork={() => onFork(row.id)}
            onDelete={() => setDeleting(row)}
          />
        ));
        return (
          <div key={group.key} className="mt-2 first:mt-0">
            {group.label && !flat && (
              <div className="flex items-center gap-1.5 px-2 py-1.5 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
                {group.key === "pinned" ? (
                  <PushPin className="size-3 shrink-0" aria-hidden="true" />
                ) : (
                  <CalendarBlank className="size-3 shrink-0" aria-hidden="true" />
                )}
                {group.label}
              </div>
            )}
            {onReorder ? (
              <Reorder.Group axis="y" values={ids} onReorder={onReorder}>
                {rows}
              </Reorder.Group>
            ) : (
              <ul>{rows}</ul>
            )}
          </div>
        );
      })}
      {onReorder && (
        <div role="status" aria-live="polite" className="sr-only">
          {moveStatus}
        </div>
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        variant="danger"
        title={msg("auto.features.agent.panel.components.conversationdrawer.delete_title")}
        description={msg("auto.features.agent.panel.components.conversationdrawer.delete_body")}
        confirmLabel={msg("auto.features.agent.panel.components.conversationdrawer.delete")}
        cancelLabel={msg("auto.features.agent.panel.components.conversationdrawer.cancel")}
        onConfirm={() => {
          if (deleting) onDelete(deleting.id);
          setDeleting(null);
        }}
      />
    </div>
  );
}

/**
 * A one-line chat title that clips at the row's end with a fade, and no "…".
 *
 * CSS `text-overflow` jumps one letter at a time and cannot animate. Here the text
 * fades out over a short gradient at the end, so the letters a wider sidebar
 * uncovers fade in pixel by pixel. The fade comes and goes with the sidebar
 * toggle's settle curve when the title starts or stops overflowing.
 *
 * Args:
 *   title: The full title, for the hover tooltip.
 *   children: The rendered title.
 */
function ClippedTitle({ title, children }: { title: string; children: React.ReactNode }) {
  const boxRef = React.useRef<HTMLSpanElement>(null);
  const textRef = React.useRef<HTMLSpanElement>(null);
  const [clipped, setClipped] = React.useState(false);
  React.useLayoutEffect(() => {
    const box = boxRef.current;
    const text = textRef.current;
    if (!box || !text || typeof ResizeObserver !== "function") return;
    const measure = () => setClipped(text.offsetWidth > box.clientWidth + 1);
    measure();
    // The box resizes with the sidebar; the text resizes on a rename or a reveal.
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    observer.observe(text);
    return () => observer.disconnect();
  }, []);
  return (
    <span className="block min-w-0 flex-1" title={title}>
      <span
        ref={boxRef}
        className={cn(
          "block overflow-hidden whitespace-nowrap font-medium leading-tight",
          "[mask-image:linear-gradient(to_right,#000_calc(100%-2em),transparent)] [mask-position:left] [mask-repeat:no-repeat]",
          "rtl:[mask-image:linear-gradient(to_left,#000_calc(100%-2em),transparent)] rtl:[mask-position:right]",
          "transition-[mask-size] duration-300 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none",
          // A wider mask pushes the fade past the end, so a title that fits shows whole.
          clipped ? "[mask-size:100%_100%]" : "[mask-size:calc(100%+2em)_100%]",
        )}
      >
        <span ref={textRef} className="inline-block">
          {children}
        </span>
      </span>
    </span>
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
  /** Set when the user can move the row: called with -1 (up) or 1 (down). */
  onMove?: (delta: number) => void;
  onPick: (id: string) => void;
  onTogglePin: (id: string, pinned: boolean) => void;
  /** The row shows its title in a text field. */
  renaming: boolean;
  onRenameStart: () => void;
  /** Called with the trimmed new title, or null when the user cancels. */
  onRenameEnd: (title: string | null) => void;
  onCopy: () => void;
  onFork: () => void;
  onDelete: () => void;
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
    <div className="px-2 py-1.5">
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

function ConversationRow({
  row,
  active,
  unread,
  busy,
  waiting,
  hideWorkspace,
  onMove,
  onPick,
  onTogglePin,
  renaming,
  onRenameStart,
  onRenameEnd,
  onCopy,
  onFork,
  onDelete,
}: RowProps) {
  const [menuOpen, setMenuOpen] = React.useState(false);
  // A right-click opens the same menu at the pointer; the dots button opens it under itself.
  const [menuAtPointer, setMenuAtPointer] = React.useState(false);
  const pointer = React.useRef({ getBoundingClientRect: () => new DOMRect() });
  const openMenu = (open: boolean) => {
    setMenuOpen(open);
    if (!open) setMenuAtPointer(false);
  };
  const controls = useDragControls();
  // A drag that ends on the row also sends a click; that click must not open the chat.
  const dragged = React.useRef(false);
  const showUnread = unread && !active;
  const status = chatRowStatus({ question: waiting, busy, unread, active });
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
  const body = renaming ? (
    <RenameField title={row.title} onEnd={onRenameEnd} />
  ) : (
    // The same box, type and spacing as an optimization row, so the two lists line up.
    <div
      className={cn(
        SIDEBAR_ROW_CLASS,
        active
          ? SIDEBAR_ROW_ACTIVE_CLASS
          : cn(
              menuOpen ? SIDEBAR_ROW_OPEN_CLASS : SIDEBAR_ROW_IDLE_CLASS,
              showUnread ? "text-foreground" : "text-muted-foreground",
            ),
      )}
    >
      <button
        type="button"
        onClick={() => {
          if (!dragged.current) onPick(row.id);
        }}
        onContextMenu={(e) => {
          e.preventDefault();
          const point = new DOMRect(e.clientX, e.clientY, 0, 0);
          pointer.current = { getBoundingClientRect: () => point };
          setMenuAtPointer(true);
          setMenuOpen(true);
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
        {status && (
          // The menu button always holds the row's end, so the live mark leads the title.
          <span className="inline-flex shrink-0">
            <SidebarRowStatusMark status={status} label={STATUS_LABEL[status]()} />
          </span>
        )}
        <ClippedTitle title={title}>
          <RevealTitle text={title} from={titleBeforeRename} />
        </ClippedTitle>
        {row.workspace && !hideWorkspace && (
          <span
            className="min-w-0 max-w-[40%] shrink truncate text-[0.625rem] text-muted-foreground/70"
            title={workspaceFullName(row.workspace)}
            dir="auto"
          >
            {workspaceShortName(row.workspace)}
          </span>
        )}
        {row.pinned && (
          <PushPin className="size-2.5 shrink-0 text-muted-foreground/60" aria-hidden="true" />
        )}
      </button>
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
            autoTooltip={false}
            className={cn(SIDEBAR_ROW_MENU_CLASS, "scale-100 opacity-100")}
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
            onClick={(e) => e.stopPropagation()}
          >
            <PopoverPrimitive.Close asChild>
              <button type="button" onClick={onRenameStart} className={COMPACT_POPOVER_ITEM_CLASS}>
                <PencilSimple className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">
                  {msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
                </span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button type="button" onClick={onCopy} className={COMPACT_POPOVER_ITEM_CLASS}>
                <Copy className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("agent.copy_chat.label")}</span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button type="button" onClick={onFork} className={COMPACT_POPOVER_ITEM_CLASS}>
                <GitFork className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("agent.fork.label")}</span>
              </button>
            </PopoverPrimitive.Close>
            <div role="separator" className="mx-3.5 my-1 border-t border-border/40" />
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                onClick={() => onTogglePin(row.id, !row.pinned)}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <PushPin
                  className={cn(COMPACT_POPOVER_ICON_CLASS, row.pinned && "text-foreground")}
                  aria-hidden="true"
                />
                <span className="flex-1 text-start">
                  {row.pinned
                    ? msg("auto.features.agent.panel.components.conversationdrawer.unpin")
                    : msg("auto.features.agent.panel.components.conversationdrawer.pin")}
                </span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                onClick={onDelete}
                className={cn(
                  COMPACT_POPOVER_ITEM_CLASS,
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
  if (!onMove) return <li className="group/row relative">{body}</li>;
  return (
    <Reorder.Item
      value={row.id}
      dragListener={false}
      dragControls={controls}
      onDragStart={() => {
        dragged.current = true;
      }}
      onDragEnd={() => {
        window.setTimeout(() => {
          dragged.current = false;
        }, 0);
      }}
      className="group/row relative select-none"
    >
      {body}
    </Reorder.Item>
  );
}
