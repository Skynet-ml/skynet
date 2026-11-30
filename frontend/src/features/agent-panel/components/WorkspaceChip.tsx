"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { Popover as PopoverPrimitive } from "radix-ui";

import { desktopFolderBridge, RepoPicker } from "@/features/submit";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
} from "@/shared/ui/compact-popover-menu";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Folder, GitBranch, GithubLogo, MinusCircle } from "@/shared/ui/icons";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

import type { ConversationSummary } from "../lib/conversation-api";
import {
  workspaceFullName,
  workspaceKey,
  workspaceShortName,
  type ChatWorkspace,
} from "../lib/chat-workspace";

const RECENT_LIMIT = 5;

// A tooltip takes the page's direction, so in an RTL page a path's leading "/"
// moves to its far end. The left-to-right mark keeps the path in LTR order.
const ltrTitle = (workspace: ChatWorkspace) => `‎${workspaceFullName(workspace)}`;

/**
 * Pick the workspaces of the newest chats, for the chip's Recent section.
 *
 * Args:
 *   chats: The loaded chats.
 *   current: The workspace the chat has now; it does not show.
 *   allowFolder: Whether local folders can show.
 *
 * Returns:
 *   Up to five distinct workspaces, newest chat first.
 */
function recentWorkspaces(
  chats: readonly ConversationSummary[],
  current: ChatWorkspace | null,
  allowFolder: boolean,
): ChatWorkspace[] {
  const seen = new Set(current ? [workspaceKey(current)] : []);
  const recent: ChatWorkspace[] = [];
  const newest = [...chats].sort((a, b) => Date.parse(b.updatedAt) - Date.parse(a.updatedAt));
  for (const chat of newest) {
    const workspace = chat.workspace;
    if (!workspace || (workspace.provider === "local" && !allowFolder)) continue;
    const key = workspaceKey(workspace);
    if (seen.has(key)) continue;
    seen.add(key);
    recent.push(workspace);
    if (recent.length === RECENT_LIMIT) break;
  }
  return recent;
}

/**
 * The composer chip that binds a chat to a GitHub repository or a local folder.
 *
 * `allowFolder` is true only for a local chat; the folder item also needs the desktop bridge.
 * `chats` are the loaded chats; their workspaces fill the menu's Recent section.
 */
export function WorkspaceChip({
  value,
  onChange,
  allowFolder,
  chats,
}: {
  value: ChatWorkspace | null;
  onChange: (workspace: ChatWorkspace | null) => void;
  allowFolder: boolean;
  chats: readonly ConversationSummary[];
}) {
  const [menuOpen, setMenuOpen] = React.useState(false);
  const [pickerOpen, setPickerOpen] = React.useState(false);
  // The bridge is on `window`, so read it after mount to keep the server render the same.
  const [bridge, setBridge] = React.useState(false);
  React.useEffect(() => setBridge(desktopFolderBridge()), []);

  const pickFolder = async () => {
    setMenuOpen(false);
    try {
      const path = await window.skynetDesktop?.pickFolder?.();
      if (path) onChange({ provider: "local", repository: null, path });
    } catch {
      toast.error(msg("submit.v2.repo.folder.pick_failed"));
    }
  };

  const Icon = !value ? GitBranch : value.provider === "local" ? Folder : GithubLogo;
  // Only the open menu shows the Recent section.
  const recent = menuOpen ? recentWorkspaces(chats, value, allowFolder && bridge) : [];
  return (
    <>
      <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
        <PopoverPrimitive.Trigger asChild>
          <button
            type="button"
            aria-label={msg("agent.workspace.menu_label")}
            title={value ? ltrTitle(value) : undefined}
            className={cn(
              "inline-flex h-9 min-h-[44px] min-w-0 max-w-48 shrink cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-xs transition-all duration-150 hover:bg-accent/60 active:scale-[0.97] md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
              value ? "text-foreground" : "text-muted-foreground",
            )}
          >
            <Icon className="size-3.5 shrink-0" aria-hidden="true" />
            <span className="truncate" dir="auto">
              {value ? workspaceShortName(value) : msg("agent.workspace.none")}
            </span>
          </button>
        </PopoverPrimitive.Trigger>
        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Content
            align="start"
            side="top"
            sideOffset={6}
            collisionPadding={8}
            className={COMPACT_POPOVER_PANEL_CLASS}
          >
            {recent.length > 0 && (
              <>
                <div className="px-3 py-1.5 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
                  {msg("agent.workspace.recent")}
                </div>
                {recent.map((workspace) => {
                  const RecentIcon = workspace.provider === "local" ? Folder : GithubLogo;
                  return (
                    <button
                      key={workspaceKey(workspace)}
                      type="button"
                      title={ltrTitle(workspace)}
                      onClick={() => {
                        setMenuOpen(false);
                        onChange(workspace);
                      }}
                      className={COMPACT_POPOVER_ITEM_CLASS}
                    >
                      <RecentIcon className={COMPACT_POPOVER_ICON_CLASS} />
                      <span className="min-w-0 truncate" dir="auto">
                        {workspaceShortName(workspace)}
                      </span>
                    </button>
                  );
                })}
                <div role="separator" className="mx-3.5 my-1 border-t border-border/40" />
              </>
            )}
            <button
              type="button"
              onClick={() => {
                setMenuOpen(false);
                setPickerOpen(true);
              }}
              className={COMPACT_POPOVER_ITEM_CLASS}
            >
              <GithubLogo className={COMPACT_POPOVER_ICON_CLASS} />
              {msg("agent.workspace.choose_repo")}
            </button>
            {allowFolder && bridge && (
              <button type="button" onClick={() => void pickFolder()} className={COMPACT_POPOVER_ITEM_CLASS}>
                <Folder className={COMPACT_POPOVER_ICON_CLASS} />
                {msg("agent.workspace.choose_folder")}
              </button>
            )}
            {value && (
              <button
                type="button"
                onClick={() => {
                  setMenuOpen(false);
                  onChange(null);
                }}
                className={COMPACT_POPOVER_ITEM_CLASS}
              >
                <MinusCircle className={COMPACT_POPOVER_ICON_CLASS} />
                {msg("agent.workspace.none")}
              </button>
            )}
          </PopoverPrimitive.Content>
        </PopoverPrimitive.Portal>
      </PopoverPrimitive.Root>
      <Dialog open={pickerOpen} onOpenChange={setPickerOpen}>
        <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
          <DialogTitleRow title={msg("agent.workspace.picker_title")} />
          {pickerOpen && (
            <RepoPicker
              value=""
              onPick={(repo) => {
                setPickerOpen(false);
                onChange({ provider: "github", repository: repo.full_name, path: null });
              }}
            />
          )}
        </DialogContent>
      </Dialog>
    </>
  );
}
