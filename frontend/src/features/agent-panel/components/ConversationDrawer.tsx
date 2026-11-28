"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import { PingDot } from "@/shared/ui/ping-dot";
import * as React from "react";
import { DotsThree, PencilSimple, PushPin, PushPinSlash, Trash } from "@/shared/ui/icons";

import { Input } from "@/shared/ui/primitives/input";
import { Popover as PopoverPrimitive } from "radix-ui";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
} from "@/shared/ui/compact-popover-menu";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { cn } from "@/shared/lib/utils";
import { Button } from "@/shared/ui/primitives/button";
import { msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { ConversationDrawerSkeleton } from "./ConversationDrawerSkeleton";

import type { ConversationSummary } from "../lib/conversation-api";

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
  query: string;
  onPick: (id: string) => void;
  onRename: (id: string, title: string) => void;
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
function groupConversationsByRecency(rows: ConversationSummary[]): ConversationGroup[] {
  const pinned: ConversationSummary[] = [];
  const dated = new Map<string, ConversationGroup>();
  const today = dayStart(new Date());

  for (const row of rows) {
    if (row.pinned) {
      pinned.push(row);
      continue;
    }
    const updated = new Date(row.updatedAt ?? 0);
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
  query,
  onPick,
  onRename,
  onTogglePin,
  onDelete,
}: ConversationListProps) {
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
        title={
          query.trim()
            ? msg("auto.features.agent.panel.components.conversationdrawer.no_results")
            : msg("auto.features.agent.panel.components.conversationdrawer.empty")
        }
      />
    );
  }
  return (
    <div className="swap-in">
      {groupConversationsByRecency(conversations).map((group) => (
        <div key={group.key} className="mt-3">
          <div className="px-2 pb-1 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
            {group.label}
          </div>
          <ul className="space-y-px">
            {group.rows.map((row) => (
              <ConversationRow
                key={row.id}
                row={row}
                active={row.id === activeId}
                unread={unreadIds.has(row.id)}
                busy={busyIds.has(row.id)}
                onPick={onPick}
                onTogglePin={onTogglePin}
                onRename={() => setRenaming(row)}
                onDelete={() => setDeleting(row)}
              />
            ))}
          </ul>
        </div>
      ))}
      <RenameDialog
        row={renaming}
        onClose={() => setRenaming(null)}
        onSave={(title) => {
          if (renaming && title !== renaming.title) onRename(renaming.id, title);
          setRenaming(null);
        }}
      />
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
 * The "Rename chat" dialog. Each open starts with that chat's full title in the
 * draft and the focus selects all of it. It stays mounted, so closing animates.
 *
 * Args:
 *   row: The chat to rename, or null when the dialog is closed.
 *   onClose: Called on Cancel, Escape or a click outside.
 *   onSave: Called with the trimmed, non-empty title.
 */
function RenameDialog({
  row,
  onClose,
  onSave,
}: {
  row: ConversationSummary | null;
  onClose: () => void;
  onSave: (title: string) => void;
}) {
  const [draft, setDraft] = React.useState(row?.title ?? "");
  const [shownRow, setShownRow] = React.useState(row);
  if (row !== shownRow) {
    setShownRow(row);
    if (row) setDraft(row.title);
  }
  const trimmed = draft.trim();
  return (
    <Dialog open={row !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md">
        <form
          className="contents"
          onSubmit={(e) => {
            e.preventDefault();
            if (trimmed) onSave(trimmed);
          }}
        >
          <DialogTitleRow
            title={msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
            description={msg("auto.features.agent.panel.components.conversationdrawer.rename_hint")}
          />
          <Input
            autoFocus
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onFocus={(e) => e.currentTarget.select()}
            placeholder={msg(
              "auto.features.agent.panel.components.conversationdrawer.rename_placeholder",
            )}
            aria-label={msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
          />
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              {msg("auto.features.agent.panel.components.conversationdrawer.cancel")}
            </Button>
            <Button type="submit" disabled={!trimmed}>
              {msg("auto.features.agent.panel.components.conversationdrawer.save")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

interface RowProps {
  row: ConversationSummary;
  active: boolean;
  unread: boolean;
  busy: boolean;
  onPick: (id: string) => void;
  onTogglePin: (id: string, pinned: boolean) => void;
  onRename: () => void;
  onDelete: () => void;
}

// Hidden actions must not take clicks. Touch screens have no hover, so they
// always show the actions there (the age gives way to them).
const ROW_ACTIONS_CLASS =
  "pointer-events-none opacity-0 group-hover/row:pointer-events-auto group-hover/row:opacity-100 group-focus-within/row:pointer-events-auto group-focus-within/row:opacity-100 pointer-coarse:pointer-events-auto pointer-coarse:opacity-100";

const HOVER_BUTTON_CLASS =
  "size-6 rounded-md text-muted-foreground hover:bg-foreground/10 hover:text-foreground";

function ConversationRow({
  row,
  active,
  unread,
  busy,
  onPick,
  onTogglePin,
  onRename,
  onDelete,
}: RowProps) {
  const [menuOpen, setMenuOpen] = React.useState(false);
  const showUnread = unread && !active;
  const title =
    row.title || msg("auto.features.agent.panel.components.conversationdrawer.untitled");

  return (
    <li className="group/row relative">
      <button
        type="button"
        onClick={() => onPick(row.id)}
        aria-current={active ? "page" : undefined}
        className={cn(
          "flex h-11 w-full lg:h-[30px] cursor-pointer items-center gap-1.5 rounded-lg ps-2 pe-2 text-start text-sm transition-colors duration-100",
          "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
          active
            ? "bg-accent text-foreground"
            : cn(
                "hover:bg-accent/60",
                menuOpen && "bg-accent/60",
                showUnread ? "text-foreground" : "text-foreground/80",
              ),
        )}
      >
        {busy ? (
          <span aria-label={msg("agent.parallel.busy_indicator")} className="shrink-0">
            <PingDot size="sm" tone="agent" />
          </span>
        ) : showUnread ? (
          <span
            aria-label={msg(
              "auto.features.agent.panel.components.conversationdrawer.unread_indicator",
            )}
            className="size-2 shrink-0 rounded-full bg-primary-fill"
          />
        ) : (
          row.pinned && (
            <PushPin className="size-3 shrink-0 text-muted-foreground" aria-hidden="true" />
          )
        )}
        <span className={cn("min-w-0 flex-1 truncate", showUnread && "font-medium")}>{title}</span>
        {row.source === "hosted" && (
          <span className="shrink-0 rounded border border-border px-1 text-[0.625rem] font-medium text-muted-foreground">
            {msg("agent.web_chat.tag")}
          </span>
        )}
        {/* The age gives way to the row actions on hover, in the same place. */}
        <span
          className={cn(
            "shrink-0 text-xs tabular-nums text-muted-foreground",
            "pointer-coarse:hidden group-hover/row:invisible group-focus-within/row:invisible",
            menuOpen && "invisible",
          )}
        >
          {shortAge(row.updatedAt)}
        </span>
      </button>
      <div
        className={cn(
          "absolute inset-y-0 end-1 flex items-center gap-0.5",
          ROW_ACTIONS_CLASS,
          menuOpen && "pointer-events-auto opacity-100",
        )}
      >
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          autoTooltip={false}
          onClick={() => onTogglePin(row.id, !row.pinned)}
          className={HOVER_BUTTON_CLASS}
          aria-label={
            row.pinned
              ? msg("auto.features.agent.panel.components.conversationdrawer.unpin")
              : msg("auto.features.agent.panel.components.conversationdrawer.pin")
          }
        >
          {row.pinned ? (
            <PushPinSlash className="size-3.5" aria-hidden="true" />
          ) : (
            <PushPin className="size-3.5" aria-hidden="true" />
          )}
        </Button>
        <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
          <PopoverPrimitive.Trigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              autoTooltip={false}
              className={cn(HOVER_BUTTON_CLASS, menuOpen && "bg-foreground/10 text-foreground")}
              aria-label={msg("auto.features.agent.panel.components.conversationdrawer.row_menu")}
            >
              <DotsThree className="size-3.5" aria-hidden="true" />
            </Button>
          </PopoverPrimitive.Trigger>
          <PopoverPrimitive.Portal>
            <PopoverPrimitive.Content
              align="end"
              side="bottom"
              sideOffset={6}
              collisionPadding={8}
              className={COMPACT_POPOVER_PANEL_CLASS}
            >
              <button
                type="button"
                onClick={() => {
                  onTogglePin(row.id, !row.pinned);
                  setMenuOpen(false);
                }}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                {row.pinned ? (
                  <PushPinSlash className={COMPACT_POPOVER_ICON_CLASS} />
                ) : (
                  <PushPin className={COMPACT_POPOVER_ICON_CLASS} />
                )}
                {row.pinned
                  ? msg("auto.features.agent.panel.components.conversationdrawer.unpin")
                  : msg("auto.features.agent.panel.components.conversationdrawer.pin")}
              </button>
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  onRename();
                }}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <PencilSimple className={COMPACT_POPOVER_ICON_CLASS} />
                {msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
              </button>
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  onDelete();
                }}
                className={cn(
                  COMPACT_POPOVER_ITEM_CLASS,
                  "text-destructive hover:bg-destructive/10 focus-visible:bg-destructive/10",
                )}
              >
                <Trash className={cn(COMPACT_POPOVER_ICON_CLASS, "text-destructive")} />
                {msg("auto.features.agent.panel.components.conversationdrawer.delete_menu")}
              </button>
            </PopoverPrimitive.Content>
          </PopoverPrimitive.Portal>
        </PopoverPrimitive.Root>
      </div>
    </li>
  );
}
