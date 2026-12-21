"use client";

import type * as React from "react";
import { workspaceFullName, workspaceShortName, type ChatWorkspace } from "@/features/agent-panel";
import {
  CaretRight,
  ChatsCircle,
  Check,
  Envelope,
  Folder,
  FunnelSimple,
  GithubLogo,
  GitlabLogo,
  ListBullets,
  NotePencil,
} from "@/shared/ui/icons";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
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

/** Which of a group's chats the group shows. */
export type GroupFilter = "all" | "unread";

const GROUP_ACTION_CLASS =
  "flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-sm text-muted-foreground/70 opacity-0 transition-opacity duration-150 hover:bg-accent/60 hover:text-foreground focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 group-hover/project:opacity-100 data-[state=open]:opacity-100 motion-reduce:transition-none [@media(hover:none)]:opacity-100";

/**
 * The heading of one group in the sidebar lists, as the Claude app draws it: the
 * caret first, then the icon and the name. A click opens or closes the group.
 *
 * Args:
 *   icon: The group's icon.
 *   label: The group's name.
 *   title: The full name, shown on hover.
 *   open: Whether the group shows its rows.
 *   onToggle: Called when the user opens or closes the group.
 *   actions: Buttons at the end of the row.
 */
export function SidebarGroupHeader({
  icon: Icon,
  label,
  title,
  open,
  onToggle,
  actions,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  title?: string;
  open: boolean;
  onToggle: () => void;
  actions?: React.ReactNode;
}) {
  return (
    <div className="group/project flex items-center">
      <button
        type="button"
        aria-expanded={open}
        onClick={onToggle}
        title={title}
        className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded-sm px-2 py-1.5 text-start text-[0.6875rem] font-semibold text-muted-foreground/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
      >
        <CaretRight
          className={cn(
            "size-3 shrink-0 transition-transform duration-150 motion-reduce:transition-none rtl:-scale-x-100",
            open && "rotate-90",
          )}
          aria-hidden="true"
        />
        <Icon className="size-3 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1 truncate" dir="auto">
          {label}
        </span>
      </button>
      {actions && <div className="me-1 flex shrink-0 items-center gap-0.5">{actions}</div>}
    </div>
  );
}

/**
 * The filter button of one sidebar group: it picks whether the group shows all its
 * chats or only the unread ones, as the Claude app's per-project filter does.
 *
 * Args:
 *   filter: The group's filter now.
 *   onChange: Called with the filter the user picks.
 */
export function GroupFilterMenu({
  filter,
  onChange,
}: {
  filter: GroupFilter;
  onChange: (filter: GroupFilter) => void;
}) {
  const label = msg("sidebar.chats.group_filter");
  const options: ReadonlyArray<{
    value: GroupFilter;
    label: string;
    Icon: React.ComponentType<{ className?: string }>;
  }> = [
    { value: "all", label: msg("sidebar.chats.filter_all"), Icon: ListBullets },
    { value: "unread", label: msg("sidebar.chats.filter_unreads"), Icon: Envelope },
  ];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={label}
          title={label}
          // A filtered group keeps its filter button in sight.
          className={cn(GROUP_ACTION_CLASS, filter !== "all" && "text-primary opacity-100")}
        >
          <FunnelSimple className="size-3" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-40">
        {options.map(({ value, label: optionLabel, Icon }) => (
          <DropdownMenuItem
            key={value}
            className="text-[0.8125rem]"
            onSelect={() => onChange(value)}
          >
            <Icon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
            <span className="flex-1">{optionLabel}</span>
            <Check
              className={cn("size-3.5 text-primary", value !== filter && "invisible")}
              aria-hidden="true"
            />
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * The heading of one project group in the sidebar's chats and optimizations lists.
 * The name keeps its own case. With `onFilterChange`, the heading shows the group's
 * own filter. With `onNew`, a project's heading shows, on hover, the new-chat button
 * of the sidebar heading; it starts a chat in that project.
 *
 * Args:
 *   workspace: The group's project; null for the group with none.
 *   open: Whether the group shows its rows.
 *   onToggle: Called when the user opens or closes the group.
 *   onNew: Called to start a new chat in this project.
 *   filter: The group's own filter.
 *   onFilterChange: Called with the filter the user picks.
 */
export function WorkspaceGroupHeader({
  workspace,
  open,
  onToggle,
  onNew,
  filter = "all",
  onFilterChange,
}: {
  workspace: ChatWorkspace | null;
  open: boolean;
  onToggle: () => void;
  onNew?: () => void;
  filter?: GroupFilter;
  onFilterChange?: (filter: GroupFilter) => void;
}) {
  const showActions = Boolean(onFilterChange || onNew);
  return (
    <SidebarGroupHeader
      icon={workspace ? PROVIDER_ICONS[workspace.provider] : ChatsCircle}
      label={workspace ? workspaceShortName(workspace) : msg("agent.workspace.none")}
      title={workspace ? workspaceFullName(workspace) : undefined}
      open={open}
      onToggle={onToggle}
      actions={
        showActions ? (
          <>
            {onFilterChange && <GroupFilterMenu filter={filter} onChange={onFilterChange} />}
            {onNew &&
              (workspace ? (
                <button
                  type="button"
                  onClick={onNew}
                  aria-label={msg("sidebar.chats.new_in_project")}
                  title={msg("sidebar.chats.new_in_project")}
                  className={GROUP_ACTION_CLASS}
                >
                  <NotePencil className="size-3" aria-hidden="true" />
                </button>
              ) : (
                // Keeps the filter buttons in one column with the project groups' buttons.
                <span className="size-5 shrink-0" aria-hidden="true" />
              ))}
          </>
        ) : undefined
      }
    />
  );
}
