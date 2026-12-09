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
import {
  CaretUp,
  Check,
  Desktop,
  Folder,
  FolderOpen,
  GitBranch,
  GithubLogo,
  MinusCircle,
} from "@/shared/ui/icons";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { listGithubBranches } from "@/shared/lib/api";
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
 * Pick the workspaces of the newest chats, for the menu's sections.
 *
 * Args:
 *   chats: The loaded chats.
 *   current: The workspace the chat has now; it shows first, with a check mark.
 *   allowFolder: Whether local folders can show.
 *
 * Returns:
 *   Up to five distinct workspaces, the current one first, then newest chat first.
 */
function recentWorkspaces(
  chats: readonly ConversationSummary[],
  current: ChatWorkspace | null,
  allowFolder: boolean,
): ChatWorkspace[] {
  const seen = new Set(current ? [workspaceKey(current)] : []);
  const recent: ChatWorkspace[] = current ? [current] : [];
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
 * The composer's environment picker: it binds a chat to a local folder or a GitHub repository.
 *
 * Its layout follows the Codex and Claude desktop pickers: one menu, the current choice checked.
 * A local chat works in a folder on this computer or in a GitHub repository; a web chat works
 * only in a GitHub repository. A repository's branch is picked in the same menu.
 *
 * `allowFolder` is true only for a local chat; folders also need the desktop bridge, so a
 * browser tab shows only repositories.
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

  // The open menu lists the bound repository's branches; a failed list leaves the default branch.
  const repository = value && value.provider !== "local" ? value.repository : null;
  const [branches, setBranches] = React.useState<{ repo: string; names: string[]; main: string | null } | null>(
    null,
  );
  React.useEffect(() => {
    if (!menuOpen || !repository || branches?.repo === repository) return;
    let cancelled = false;
    listGithubBranches(repository)
      .then((res) => {
        if (!cancelled) setBranches({ repo: repository, names: res.branches, main: res.default_branch });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [menuOpen, repository, branches?.repo]);
  const shownBranches = branches?.repo === repository ? branches : null;
  const currentBranch = value?.branch || shownBranches?.main || null;

  const folders = allowFolder && bridge;
  const Icon = !value ? Desktop : value.provider === "local" ? Folder : GithubLogo;
  // Only the open menu reads the chats.
  const recent = menuOpen ? recentWorkspaces(chats, value, folders) : [];
  const localRecent = recent.filter((w) => w.provider === "local");
  const repoRecent = recent.filter((w) => w.provider !== "local");
  const currentKey = value ? workspaceKey(value) : null;

  const sectionLabel = (text: string) => (
    <div className="px-3 pb-1 pt-2 text-[0.625rem] font-semibold uppercase tracking-[0.12em] text-muted-foreground/60">
      {text}
    </div>
  );
  const recentItem = (workspace: ChatWorkspace) => {
    const RecentIcon = workspace.provider === "local" ? Folder : GithubLogo;
    const current = workspaceKey(workspace) === currentKey;
    return (
      <button
        key={workspaceKey(workspace)}
        type="button"
        title={ltrTitle(workspace)}
        aria-current={current || undefined}
        onClick={() => {
          setMenuOpen(false);
          if (!current) onChange(workspace);
        }}
        className={COMPACT_POPOVER_ITEM_CLASS}
      >
        <RecentIcon className={COMPACT_POPOVER_ICON_CLASS} />
        <span className="min-w-0 flex-1 truncate" dir="auto">
          {workspaceShortName(workspace)}
        </span>
        {current && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />}
      </button>
    );
  };
  return (
    <>
      <PopoverPrimitive.Root open={menuOpen} onOpenChange={setMenuOpen}>
        <TooltipButton
          side="top"
          tooltip={
            value
              ? `${ltrTitle(value)}${value.branch ? ` @ ${value.branch}` : ""}`
              : msg("agent.workspace.environment")
          }
        >
          <PopoverPrimitive.Trigger asChild>
            <button
              type="button"
              aria-label={msg("agent.workspace.menu_label")}
              className={cn(
                "inline-flex h-9 min-h-[44px] shrink-0 cursor-pointer items-center gap-1 rounded-lg px-2 text-xs transition-all duration-150 hover:bg-accent/60 active:scale-[0.97] md:min-h-0 [@media(hover:none)_and_(pointer:coarse)]:min-h-[44px]",
                value ? "text-foreground" : "text-muted-foreground",
                menuOpen && "bg-accent/60",
              )}
            >
              <Icon className="size-3.5 shrink-0" aria-hidden="true" />
              <CaretUp
                className={cn(
                  "size-3 shrink-0 text-muted-foreground transition-transform duration-200 motion-reduce:transition-none",
                  menuOpen && "rotate-180",
                )}
                aria-hidden="true"
              />
            </button>
          </PopoverPrimitive.Trigger>
        </TooltipButton>
        <PopoverPrimitive.Portal>
          <PopoverPrimitive.Content
            align="start"
            side="top"
            sideOffset={6}
            collisionPadding={8}
            className={cn(COMPACT_POPOVER_PANEL_CLASS, "min-w-56 max-w-[min(18rem,90vw)]")}
          >
            {folders && (
              <>
                {sectionLabel(msg("agent.workspace.this_computer"))}
                {localRecent.map(recentItem)}
                <button type="button" onClick={() => void pickFolder()} className={COMPACT_POPOVER_ITEM_CLASS}>
                  <FolderOpen className={COMPACT_POPOVER_ICON_CLASS} />
                  {msg("agent.workspace.choose_folder")}
                </button>
              </>
            )}
            {sectionLabel(msg("agent.workspace.repositories"))}
            {repoRecent.map(recentItem)}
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
            {value && repository && shownBranches && shownBranches.names.length > 0 && (
              <>
                {sectionLabel(msg("submit.blackbox.repo.branch_label"))}
                <div className="max-h-48 overflow-y-auto">
                  {shownBranches.names.map((name) => {
                    const current = name === currentBranch;
                    return (
                      <button
                        key={name}
                        type="button"
                        aria-current={current || undefined}
                        onClick={() => {
                          setMenuOpen(false);
                          // The default branch is stored as none, so the chat follows it if it changes.
                          if (!current) onChange({ ...value, branch: name === shownBranches.main ? null : name });
                        }}
                        className={COMPACT_POPOVER_ITEM_CLASS}
                      >
                        <GitBranch className={COMPACT_POPOVER_ICON_CLASS} />
                        <span className="min-w-0 flex-1 truncate font-mono text-[0.6875rem]" dir="ltr">
                          {name}
                        </span>
                        {current && <Check className="size-3.5 shrink-0 text-foreground" aria-hidden="true" />}
                      </button>
                    );
                  })}
                </div>
              </>
            )}
            {value && (
              <>
                <div role="separator" className="mx-3.5 my-1 border-t border-border/40" />
                <button
                  type="button"
                  onClick={() => {
                    setMenuOpen(false);
                    onChange(null);
                  }}
                  className={COMPACT_POPOVER_ITEM_CLASS}
                >
                  <MinusCircle className={COMPACT_POPOVER_ICON_CLASS} />
                  {msg("agent.workspace.no_environment")}
                </button>
              </>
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
