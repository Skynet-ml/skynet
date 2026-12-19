"use client";

import type * as React from "react";
import { workspaceFullName, workspaceShortName, type ChatWorkspace } from "@/features/agent-panel";
import { CaretRight, ChatsCircle, Folder, GithubLogo, GitlabLogo } from "@/shared/ui/icons";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

const PROVIDER_ICONS: Record<
  ChatWorkspace["provider"],
  React.ComponentType<{ className?: string }>
> = {
  github: GithubLogo,
  gitlab: GitlabLogo,
  local: Folder,
};

/**
 * The heading of one repository or folder group in the sidebar's chats and optimizations lists.
 * A click opens or closes the group. The name keeps its own case.
 *
 * Args:
 *   workspace: The group's repository or folder; null for the group with none.
 *   open: Whether the group shows its rows.
 *   onToggle: Called when the user opens or closes the group.
 */
export function WorkspaceGroupHeader({
  workspace,
  open,
  onToggle,
}: {
  workspace: ChatWorkspace | null;
  open: boolean;
  onToggle: () => void;
}) {
  const Icon = workspace ? PROVIDER_ICONS[workspace.provider] : ChatsCircle;
  return (
    <button
      type="button"
      aria-expanded={open}
      onClick={onToggle}
      title={workspace ? workspaceFullName(workspace) : undefined}
      className="flex w-full cursor-pointer items-center gap-1.5 rounded-sm px-2 py-1.5 text-start text-[0.6875rem] font-semibold text-muted-foreground/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
    >
      <Icon className="size-3 shrink-0" aria-hidden="true" />
      <span className="min-w-0 flex-1 truncate" dir="auto">
        {workspace ? workspaceShortName(workspace) : msg("agent.workspace.none")}
      </span>
      <CaretRight
        className={cn(
          "size-3 shrink-0 transition-transform duration-150 motion-reduce:transition-none rtl:-scale-x-100",
          open && "rotate-90",
        )}
        aria-hidden="true"
      />
    </button>
  );
}
