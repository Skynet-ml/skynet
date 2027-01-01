"use client";

/** The chat's header: its title (a click renames it), and the Share menu and workspace toggle. */

import * as React from "react";
import { toast } from "react-toastify";
import { Popover as PopoverPrimitive } from "radix-ui";

import { ChatPopOutItem, popOutBridge } from "@/features/pop-out";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { chatToMarkdown, downloadChatMarkdown } from "@/shared/lib/chat-export";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import { Copy, DownloadSimple, Export, ShareNetwork, SidebarSimple } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import type { AgentMessage } from "@/shared/ui/agent/types";

import { ChatShareDialog } from "./ChatShareDialog";
import { ClippedTitle, RevealTitle, TITLE_MAX_CHARS } from "./RevealTitle";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";

/**
 * Show the chat's title at the start, and the Share menu and the workspace toggle at the end.
 *
 * Args:
 *   title: The chat's title; empty before the chat has one.
 *   forkedFrom: The chat that this one is a fork of; its `onOpen` is null when the source is gone.
 *   messages: The chat's messages, for Copy chat and Export chat.
 *   onRename: Saves a new title; null when the chat is not saved yet.
 *   conversationId: The saved chat's key, for Share link; null before the chat is saved.
 *   workspace: The workspace pane's state and toggle.
 *   actions: More controls, before the Share menu.
 */
export function ChatHeader({
  title,
  forkedFrom = null,
  messages,
  onRename,
  conversationId,
  workspace,
  actions,
}: {
  title: string | undefined;
  forkedFrom?: { title: string; onOpen: (() => void) | null } | null;
  messages: readonly AgentMessage[];
  onRename: ((title: string) => void) | null;
  conversationId: string | null;
  workspace: { open: boolean; toggle: () => void };
  actions?: React.ReactNode;
}) {
  const [renaming, setRenaming] = React.useState(false);
  const rename = usePairedMay("PATCH /agent/conversations/{id}") ? onRename : null;
  // The title shows only once the chat has messages, so an untitled one reads as the sidebar row does.
  const shown =
    title?.trim() || msg("auto.features.agent.panel.components.conversationdrawer.untitled");
  const hasMessages = messages.some((m) => !m.hidden);
  const workspaceLabel = msg(
    workspace.open ? "submit.agentic_ide.hide_workspace" : "submit.agentic_ide.show_workspace",
  );

  const origin =
    forkedFrom &&
    formatMsg("shared.agent.forked_from", {
      title:
        forkedFrom.title.trim() ||
        msg("auto.features.agent.panel.components.conversationdrawer.untitled"),
    });

  return (
    // An empty chat shows only its greeting: no title and no rule under the header.
    <div
      data-chat-header
      className={cn(
        "flex h-10 shrink-0 items-center gap-2 px-3",
        hasMessages && "border-b border-border/40",
      )}
    >
      {/* A small window has the title in its own header. */}
      {!hasMessages || popOutBridge()?.chat ? null : renaming && rename ? (
        <TitleField
          title={title?.trim() ?? ""}
          onEnd={(next) => {
            setRenaming(false);
            if (next && next !== title?.trim()) rename(next);
          }}
        />
      ) : rename ? (
        // A click on the title turns it into the rename field.
        <button
          type="button"
          onClick={() => setRenaming(true)}
          title={msg("auto.features.agent.panel.components.conversationdrawer.rename_title")}
          className="min-w-0 cursor-text rounded-md px-1.5 py-1 text-start text-[13px] font-medium text-foreground transition-colors hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:outline-none"
          dir="auto"
        >
          {/* Keyed by chat, so a switch shows the next title at once; only a new name writes in. */}
          <ClippedTitle title={shown}>
            <RevealTitle key={conversationId ?? ""} text={shown} />
          </ClippedTitle>
        </button>
      ) : (
        <span
          className="min-w-0 px-1.5 py-1 text-[13px] font-medium text-foreground"
          dir="auto"
        >
          <ClippedTitle title={shown}>
            <RevealTitle key={conversationId ?? ""} text={shown} />
          </ClippedTitle>
        </span>
      )}
      {hasMessages &&
        origin &&
        (forkedFrom?.onOpen ? (
          <button
            type="button"
            onClick={forkedFrom.onOpen}
            title={origin}
            className="min-w-0 truncate rounded-md px-1.5 py-1 text-start text-xs text-muted-foreground transition-colors hover:bg-accent/60 hover:text-foreground focus-visible:bg-accent/60 focus-visible:outline-none"
            dir="auto"
          >
            {origin}
          </button>
        ) : (
          <span
            title={origin}
            className="min-w-0 truncate px-1.5 py-1 text-xs text-muted-foreground"
            dir="auto"
          >
            {origin}
          </span>
        ))}
      <div className="ms-auto flex shrink-0 items-center gap-2">
        {actions}
        {/* Always in place, so the header does not change; an empty chat has nothing to share yet. */}
        <ShareMenu
          messages={messages}
          title={title}
          conversationId={conversationId}
          disabled={!hasMessages}
        />
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-pressed={workspace.open}
              onClick={workspace.toggle}
              className={cn(
                "text-muted-foreground hover:text-foreground",
                workspace.open && "text-foreground",
              )}
              aria-label={workspaceLabel}
            >
              <SidebarSimple className="size-3.5 ltr:-scale-x-100" />
            </Button>
          </TooltipTrigger>
          <TooltipContent side="bottom">{workspaceLabel}</TooltipContent>
        </Tooltip>
      </div>
    </div>
  );
}

/**
 * The Share button and its menu: share a link to the chat, copy it as Markdown, or save it as a Markdown file.
 *
 * Args:
 *   messages: The chat's messages.
 *   title: The chat's title, for the copy's first line and the file's name.
 *   conversationId: The saved chat's key; no Share link item without it.
 *   disabled: True while the chat has no messages.
 */
function ShareMenu({
  messages,
  title,
  conversationId,
  disabled,
}: {
  messages: readonly AgentMessage[];
  title: string | undefined;
  conversationId: string | null;
  disabled: boolean;
}) {
  const label = msg("agent.chat_header.share");
  const [dialogOpen, setDialogOpen] = React.useState(false);
  const [tipOpen, setTipOpen] = React.useState(false);
  // Radix gives focus back to the button when the menu closes; that focus must not open the tooltip.
  const restoringFocus = React.useRef(false);
  const triggerRef = React.useRef<HTMLButtonElement>(null);
  const copy = () => {
    navigator.clipboard.writeText(chatToMarkdown(messages, "messages", title)).then(
      () => toast.success(msg("agent.copy_chat.copied")),
      () => toast.error(msg("clipboard.copy_failed")),
    );
  };
  return (
    <>
      <PopoverPrimitive.Root onOpenChange={() => setTipOpen(false)}>
        <Tooltip
          open={tipOpen}
          onOpenChange={(open) => setTipOpen(open && !restoringFocus.current)}
        >
          <TooltipTrigger asChild>
            <PopoverPrimitive.Trigger asChild>
              <Button
                ref={triggerRef}
                type="button"
                variant="ghost"
                size="icon-xs"
                disabled={disabled}
                aria-label={label}
                className="text-muted-foreground hover:text-foreground data-[state=open]:bg-accent/60 data-[state=open]:text-foreground"
              >
                <Export className="size-3.5" />
              </Button>
            </PopoverPrimitive.Trigger>
          </TooltipTrigger>
          <TooltipContent side="bottom">{label}</TooltipContent>
        </Tooltip>
        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Content
            align="end"
            side="bottom"
            sideOffset={6}
            collisionPadding={8}
            className={COMPACT_POPOVER_PANEL_CLASS}
            onKeyDown={moveByMenuKeys}
            onCloseAutoFocus={(event) => {
              event.preventDefault();
              restoringFocus.current = true;
              triggerRef.current?.focus({ preventScroll: true });
              restoringFocus.current = false;
            }}
          >
            <SlidingHighlight />
            {conversationId ? (
              <PopoverPrimitive.Close asChild>
                <button
                  type="button"
                  onClick={() => setDialogOpen(true)}
                  className={COMPACT_POPOVER_ITEM_CLASS}
                >
                  <ShareNetwork className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                  <span className="flex-1 text-start">{msg("agent.chat_header.share_link")}</span>
                </button>
              </PopoverPrimitive.Close>
            ) : null}
            <PopoverPrimitive.Close asChild>
              <button type="button" onClick={copy} className={COMPACT_POPOVER_ITEM_CLASS}>
                <Copy className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("agent.copy_chat.label")}</span>
              </button>
            </PopoverPrimitive.Close>
            <PopoverPrimitive.Close asChild>
              <button
                type="button"
                onClick={() => downloadChatMarkdown(messages, title)}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <DownloadSimple className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
                <span className="flex-1 text-start">{msg("agent.chat_header.export")}</span>
              </button>
            </PopoverPrimitive.Close>
            {conversationId ? <ChatPopOutItem chat={conversationId} /> : null}
          </PopoverPrimitive.Content>
        </PopoverPrimitive.Portal>
      </PopoverPrimitive.Root>
      {conversationId ? (
        <ChatShareDialog
          conversationId={conversationId}
          open={dialogOpen}
          onOpenChange={setDialogOpen}
        />
      ) : null}
    </>
  );
}

/**
 * The text field that takes the title's place while the user renames the chat.
 * Enter or a click outside saves; Escape cancels.
 *
 * Args:
 *   title: The chat's title before the rename.
 *   onEnd: Called one time, with the trimmed text, or null on Escape.
 */
function TitleField({ title, onEnd }: { title: string; onEnd: (title: string | null) => void }) {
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
    // A plain input with the title button's box, so the title keeps its exact shape while it is edited.
    <input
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
      className="field-sizing-content min-w-8 max-w-full rounded-md bg-accent/60 px-1.5 py-1 text-[13px] font-medium text-foreground outline-none"
      dir="auto"
    />
  );
}
