"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import * as React from "react";
import { Reorder, useDragControls } from "motion/react";
import { Copy, DotsThree, GitFork, PencilSimple, PushPin, Trash } from "@/shared/ui/icons";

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
  SIDEBAR_ROW_TRAILING_CLASS,
  SIDEBAR_ROW_TRAILING_HIDDEN_CLASS,
} from "@/shared/ui/sidebar-row";
import { chatRowStatus } from "@/shared/ui/sidebar-row-status";
import { SidebarRowStatusMark } from "@/shared/ui/sidebar-row-status-mark";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { ConversationDrawerSkeleton } from "./ConversationDrawerSkeleton";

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
  /** The date that orders the rows, names their day groups and shows as their age. */
  sortBy?: ConversationSortField;
  /** The empty-state title; the default says that no chat exists. */
  emptyTitle?: string;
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

const AGE_UNITS = [
  { unit: "minute", ms: 60_000, below: 60 },
  { unit: "hour", ms: 3_600_000, below: 24 },
  { unit: "day", ms: DAY_MS, below: 7 },
  { unit: "week", ms: 7 * DAY_MS, below: 5 },
] as const;

/**
 * Format how long ago a chat changed, in the short form of the Codex list ("5m", "2h", "3d", "1w").
 *
 * Args:
 *   iso: The chat's last update time.
 *
 * Returns:
 *   The short age, "now" under a minute, or a short date past four weeks.
 */
function shortAge(iso: string | null | undefined): string {
  const date = new Date(iso ?? "");
  if (Number.isNaN(date.getTime())) return "";
  const diff = Math.max(0, Date.now() - date.getTime());
  if (diff < 60_000) return msg("auto.shared.lib.formatters.literal.1");
  const locale = getActiveIntlLocale();
  for (const { unit, ms, below } of AGE_UNITS) {
    const n = Math.floor(diff / ms);
    if (n < below) {
      return new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "narrow" }).format(
        n,
      );
    }
  }
  // Narrow months read as minutes in English ("2m"), so older chats show a date.
  return date.toLocaleDateString(locale, { day: "numeric", month: "short" });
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
        variant="list"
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
            age={shortAge(row[sortBy])}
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
              <div className="px-2 py-1.5 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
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

const REVEAL_STEP_MS = 30;
const REVEAL_GRAPHEME_MS = 90;
// Letters of these scripts join or stack, so a title in one of them shows word by word.
const JOINING_SCRIPT =
  /[\p{Script=Arabic}\p{Script=Syriac}\p{Script=Devanagari}\p{Script=Bengali}\p{Script=Thai}]/u;

/**
 * Split a title into the parts that show one after the other.
 *
 * Args:
 *   text: The chat title.
 *
 * Returns:
 *   The graphemes of the title, or its words when its letters join.
 */
function revealParts(text: string): string[] {
  if (typeof Intl.Segmenter !== "function") return Array.from(text);
  const granularity = JOINING_SCRIPT.test(text) ? "word" : "grapheme";
  return Array.from(new Intl.Segmenter(undefined, { granularity }).segment(text), (s) => s.segment);
}

/**
 * A chat title that shows a new text one grapheme after the other, each from a blur,
 * as the session list of the Claude desktop app does. The first text shows at once.
 *
 * Args:
 *   text: The title to show.
 *   from: The title the row showed before this component mounted, when it showed one.
 */
function RevealTitle({ text, from = text }: { text: string; from?: string }) {
  const [shown, setShown] = React.useState(from);
  const [revealing, setRevealing] = React.useState(false);
  if (text !== shown) {
    setShown(text);
    setRevealing(true);
  }
  const parts = React.useMemo(() => (revealing ? revealParts(text) : []), [revealing, text]);
  React.useEffect(() => {
    if (!revealing) return;
    // Plain text comes back after the last part, so the letters shape and truncate as one run.
    const timer = window.setTimeout(
      () => setRevealing(false),
      parts.length * REVEAL_STEP_MS + REVEAL_GRAPHEME_MS,
    );
    return () => window.clearTimeout(timer);
  }, [revealing, parts]);
  if (!revealing) return text;
  return (
    <>
      <span className="sr-only">{text}</span>
      <span aria-hidden="true" className="title-reveal">
        {parts.map((part, index) => (
          <span key={index} style={{ "--i": index } as React.CSSProperties}>
            {part}
          </span>
        ))}
      </span>
    </>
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
  /** The short age that shows at the row's end. */
  age: string;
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
        maxLength={120}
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
  age,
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
        className={cn(SIDEBAR_ROW_HIT_CLASS, "cursor-pointer focus-visible:outline-none")}
      >
        {status && (
          // Touch keeps the menu button at the row's end, so the live mark leads the title there.
          <span className="hidden shrink-0 any-pointer-coarse:inline-flex">
            <SidebarRowStatusMark status={status} label={STATUS_LABEL[status]()} />
          </span>
        )}
        <span className="block min-w-0 flex-1 truncate font-medium leading-tight" title={title}>
          <RevealTitle text={title} from={titleBeforeRename} />
        </span>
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
        <span
          className={cn(
            SIDEBAR_ROW_TRAILING_CLASS,
            "text-[0.625rem] tabular-nums text-muted-foreground/70",
            menuOpen && SIDEBAR_ROW_TRAILING_HIDDEN_CLASS,
          )}
        >
          {status ? (
            <SidebarRowStatusMark status={status} label={STATUS_LABEL[status]()} />
          ) : (
            age
          )}
        </span>
      </button>
      <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
        <PopoverPrimitive.Trigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            onClick={(e) => {
              e.stopPropagation();
            }}
            autoTooltip={false}
            className={SIDEBAR_ROW_MENU_CLASS}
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
            align="end"
            side="bottom"
            sideOffset={6}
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
