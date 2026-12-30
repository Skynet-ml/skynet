"use client";

import type * as React from "react";
import {
  NO_WORKSPACE_ICON,
  WORKSPACE_ICONS,
  workspaceFullName,
  workspaceShortName,
  type ChatWorkspace,
} from "@/features/agent-panel";
import {
  CaretDown,
  CaretRight,
  Check,
  Envelope,
  FunnelSimple,
  ListBullets,
  Plus,
} from "@/shared/ui/icons";
import { EmptyState } from "@/shared/ui/empty-state";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { ignoreForeignPress, openMenuByKey } from "@/shared/ui/sidebar-row";
import { Button } from "@/shared/ui/primitives/button";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuSub,
  ContextMenuSubContent,
  ContextMenuSubTrigger,
  ContextMenuTrigger,
} from "@/shared/ui/primitives/context-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";

/** Which of a group's chats the group shows. */
export type GroupFilter = "all" | "unread";

// The trailing buttons stay hidden until the heading has the pointer or the focus, or their menu is open.
const GROUP_ACTION_CLASS =
  "size-6 rounded-lg text-muted-foreground opacity-0 hover:text-foreground focus-visible:opacity-100 group-hover/project:opacity-100 group-focus-within/project:opacity-100 data-[state=open]:opacity-100 [@media(hover:none)]:opacity-100";

type MenuIcon = React.ComponentType<{ className?: string }>;

/** The parts of one menu kind, so the heading menus and the right-click menus share their items. */
export interface MenuParts {
  Item: React.ComponentType<{
    className?: string;
    disabled?: boolean;
    onSelect?: (event: Event) => void;
    children?: React.ReactNode;
  }>;
  Separator: React.ComponentType<{ className?: string }>;
  Sub: React.ComponentType<{ children?: React.ReactNode }>;
  SubTrigger: React.ComponentType<{ className?: string; children?: React.ReactNode }>;
  SubContent: React.ComponentType<{ className?: string; children?: React.ReactNode }>;
}
/** The right-click menu's parts. */
export const CONTEXT_MENU_PARTS: MenuParts = {
  Item: ContextMenuItem,
  Separator: ContextMenuSeparator,
  Sub: ContextMenuSub,
  SubTrigger: ContextMenuSubTrigger,
  SubContent: ContextMenuSubContent,
};
/** The button menu's parts. */
export const DROPDOWN_MENU_PARTS: MenuParts = {
  Item: DropdownMenuItem,
  Separator: DropdownMenuSeparator,
  Sub: DropdownMenuSub,
  SubTrigger: DropdownMenuSubTrigger,
  SubContent: DropdownMenuSubContent,
};
const MENU_ITEM_CLASS = "text-[0.8125rem]";
const MENU_ICON_CLASS = "size-4 shrink-0 text-muted-foreground";
// The width of every sidebar view menu: the list's right-click menu, a heading's menus and the new menu.
export const VIEW_MENU_CLASS = "w-56";

/**
 * Render one action row of a sidebar menu: its icon, then its name.
 *
 * Args:
 *   P: The menu kind's parts.
 *   key: The React key.
 *   IconOf: The icon before the name.
 *   label: The row's name.
 *   onSelect: Called when the user picks the row.
 *   options: `disabled` turns the row off; `destructive` paints it in the danger color.
 */
export function menuAction(
  P: MenuParts,
  key: string,
  IconOf: MenuIcon,
  label: string,
  onSelect: () => void,
  { disabled = false, destructive = false }: { disabled?: boolean; destructive?: boolean } = {},
) {
  return (
    <P.Item
      key={key}
      className={cn(MENU_ITEM_CLASS, destructive && "text-destructive")}
      disabled={disabled}
      onSelect={onSelect}
    >
      <IconOf className={destructive ? "size-4 shrink-0" : MENU_ICON_CLASS} aria-hidden="true" />
      {label}
    </P.Item>
  );
}

/**
 * The empty state of a sidebar list. The Chats list and the Optimizations list
 * both show it, so an empty list looks the same in both modes.
 *
 * Args:
 *   icon: The mode's icon.
 *   title: The line under the icon.
 */
export function SidebarListEmpty({ icon, title }: { icon: MenuIcon; title: string }) {
  return (
    <EmptyState
      icon={icon}
      iconWrap="tile"
      title={title}
      className="px-1 py-10 [&_p]:max-w-[16rem] [&_p]:text-[1.03125rem] [&_p]:text-balance [&_p:first-of-type]:text-[1.21875rem]"
    />
  );
}

/**
 * The row of a sidebar list that did not load, in place of its empty state.
 *
 * Args:
 *   message: What did not load.
 *   onRetry: Reads the list again.
 *   retrying: Whether that read runs now.
 */
export function SidebarListError({
  message,
  onRetry,
  retrying,
}: {
  message: string;
  onRetry: () => void;
  retrying: boolean;
}) {
  return (
    <InlineErrorRow
      message={message}
      className="mt-2 items-center py-2 text-lg"
      action={
        <RetryIconButton
          label={msg("settings.retry")}
          onClick={onRetry}
          loading={retrying}
          loadingName="sidebar-list-retry"
        />
      }
    />
  );
}

/**
 * Render one choice of a sidebar view submenu, with a check on the chosen one.
 *
 * Args:
 *   P: The menu kind's parts.
 *   key: The React key.
 *   label: The choice's name.
 *   selected: Whether the choice is the chosen one.
 *   onSelect: Called when the user picks the choice.
 *   disabled: Whether the choice is off.
 *   IconOf: The icon before the name.
 */
export function menuChoice(
  P: MenuParts,
  key: string,
  label: string,
  selected: boolean,
  onSelect: () => void,
  disabled = false,
  IconOf?: MenuIcon,
) {
  return (
    <P.Item key={key} className={MENU_ITEM_CLASS} disabled={disabled} onSelect={onSelect}>
      {IconOf && <IconOf className={MENU_ICON_CLASS} aria-hidden="true" />}
      <span className="flex-1">{label}</span>
      <Check className={cn("size-3.5 text-primary", !selected && "invisible")} aria-hidden="true" />
    </P.Item>
  );
}

/**
 * Render one submenu row of a sidebar view menu: its icon, its name, the value now (if any) and a caret.
 *
 * Args:
 *   P: The menu kind's parts.
 *   IconOf: The icon before the name.
 *   label: The row's name.
 *   value: The value now, or null to show none.
 *   children: The submenu's choices.
 */
export function menuSubmenu(
  P: MenuParts,
  IconOf: MenuIcon,
  label: string,
  value: string | null,
  children: React.ReactNode,
) {
  return (
    <P.Sub>
      <P.SubTrigger className={MENU_ITEM_CLASS}>
        <IconOf className={MENU_ICON_CLASS} aria-hidden="true" />
        <span className="flex-1">{label}</span>
        {value && <span className="text-[0.8125rem] text-muted-foreground">{value}</span>}
        <CaretRight
          className="size-3.5 text-muted-foreground rtl:-scale-x-100"
          aria-hidden="true"
        />
      </P.SubTrigger>
      <P.SubContent className="min-w-44">{children}</P.SubContent>
    </P.Sub>
  );
}

/**
 * The heading of one group in the sidebar lists: the name, then a caret that shows
 * on hover. A click opens or closes the group. A right-click opens `menu`.
 * Without `onToggle` the name is a plain label with no caret, as for a section title.
 *
 * Args:
 *   label: The group's name.
 *   icon: The icon before the name.
 *   title: The full name, shown on hover.
 *   open: Whether the group shows its rows.
 *   onToggle: Called when the user opens or closes the group.
 *   actions: Buttons at the end of the row.
 *   menu: The items of the heading's right-click menu.
 *   className: Extra classes for the row, such as a smaller top margin.
 */
export function SidebarGroupHeader({
  label,
  icon: Icon,
  title,
  open,
  onToggle,
  actions,
  menu,
  className,
}: {
  label: string;
  icon?: React.ComponentType<{ className?: string }>;
  title?: string;
  open?: boolean;
  onToggle?: () => void;
  actions?: React.ReactNode;
  menu?: React.ReactNode;
  className?: string;
}) {
  const name = (
    <>
      {Icon && <Icon className="size-6 shrink-0" aria-hidden="true" />}
      <span className="min-w-0 truncate" dir="auto">
        {label}
      </span>
    </>
  );
  const header = (
    <div
      className={cn(
        "group/project mt-5 mb-1 flex h-10 items-center gap-1 ps-2.5 pe-1 text-[1.3125rem] text-muted-foreground",
        className,
      )}
    >
      {onToggle ? (
        <button
          type="button"
          aria-expanded={open}
          onClick={onToggle}
          onKeyDown={menu ? openMenuByKey : undefined}
          title={title}
          className="flex h-full min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded-sm text-start hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
        >
          {name}
          <CaretDown
            className={cn(
              "size-3.5 shrink-0 opacity-0 transition-[opacity,rotate] duration-150 group-hover/project:opacity-100 group-focus-within/project:opacity-100 motion-reduce:transition-none",
              !open && "-rotate-90 rtl:rotate-90",
            )}
            aria-hidden="true"
          />
        </button>
      ) : (
        <div className="flex h-full min-w-0 flex-1 items-center gap-1.5" title={title}>
          {name}
        </div>
      )}
      {actions && <div className="flex shrink-0 items-center">{actions}</div>}
    </div>
  );
  if (!menu) return header;
  return (
    <ContextMenu>
      <ContextMenuTrigger
        asChild
        onContextMenu={ignoreForeignPress}
        onPointerDown={ignoreForeignPress}
      >
        {header}
      </ContextMenuTrigger>
      <ContextMenuContent className={VIEW_MENU_CLASS}>{menu}</ContextMenuContent>
    </ContextMenu>
  );
}

/**
 * The "+" button of one sidebar group: it starts a new item of the group's kind,
 * a chat in a chat group or an optimization in the Optimizations section.
 *
 * Args:
 *   label: The button's name, shown as its tooltip.
 *   onClick: Called when the user clicks the button.
 */
export function GroupNewButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-xs"
      aria-label={label}
      onClick={onClick}
      className={GROUP_ACTION_CLASS}
    >
      <Plus className="size-4" aria-hidden="true" />
    </Button>
  );
}

/**
 * The menu button at the end of a sidebar heading. It stays hidden until the
 * heading has the pointer, and stays in sight in the primary color while
 * `active` (a filter narrows the list). The Chats group filter and the
 * Optimizations filter and sort button both use it.
 *
 * Args:
 *   label: The button's accessible name.
 *   active: Whether a filter is on.
 *   className: The menu's width class.
 *   children: The menu's rows.
 */
export function GroupMenuButton({
  label,
  active,
  className,
  children,
}: {
  label: string;
  active: boolean;
  className: string;
  children: React.ReactNode;
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={label}
          className={cn(GROUP_ACTION_CLASS, active && "text-primary opacity-100")}
        >
          <FunnelSimple className="size-4" aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className={className}>
        {children}
      </DropdownMenuContent>
    </DropdownMenu>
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
  const options: ReadonlyArray<{ value: GroupFilter; label: string; Icon: MenuIcon }> = [
    { value: "all", label: msg("sidebar.chats.filter_all"), Icon: ListBullets },
    { value: "unread", label: msg("sidebar.chats.filter_unreads"), Icon: Envelope },
  ];
  return (
    <GroupMenuButton
      label={msg("sidebar.chats.group_filter")}
      active={filter !== "all"}
      className="min-w-40"
    >
      {options.map(({ value, label, Icon }) =>
        menuChoice(
          DROPDOWN_MENU_PARTS,
          value,
          label,
          value === filter,
          () => onChange(value),
          false,
          Icon,
        ),
      )}
    </GroupMenuButton>
  );
}

/**
 * The heading of one project group in the sidebar's chats and optimizations lists.
 * The name keeps its own case. With `onFilterChange`, the heading shows the group's
 * own filter. With `onNew`, the heading shows, on hover, a "+" button that starts a
 * chat in that project.
 *
 * Args:
 *   workspace: The group's project; null for the group with none.
 *   open: Whether the group shows its rows.
 *   onToggle: Called when the user opens or closes the group.
 *   onNew: Called to start a new chat in this project.
 *   filter: The group's own filter.
 *   onFilterChange: Called with the filter the user picks.
 *   menu: The items of the heading's right-click menu.
 */
export function WorkspaceGroupHeader({
  workspace,
  open,
  onToggle,
  onNew,
  filter = "all",
  onFilterChange,
  menu,
}: {
  workspace: ChatWorkspace | null;
  open: boolean;
  onToggle: () => void;
  onNew?: () => void;
  filter?: GroupFilter;
  onFilterChange?: (filter: GroupFilter) => void;
  menu?: React.ReactNode;
}) {
  const showActions = Boolean(onFilterChange || onNew);
  return (
    <SidebarGroupHeader
      label={workspace ? workspaceShortName(workspace) : msg("agent.workspace.none")}
      icon={workspace ? WORKSPACE_ICONS[workspace.provider] : NO_WORKSPACE_ICON}
      title={workspace ? workspaceFullName(workspace) : undefined}
      open={open}
      onToggle={onToggle}
      menu={menu}
      actions={
        showActions ? (
          <>
            {onFilterChange && <GroupFilterMenu filter={filter} onChange={onFilterChange} />}
            {onNew && (
              <GroupNewButton label={msg("sidebar.chats.new_in_project")} onClick={onNew} />
            )}
          </>
        ) : undefined
      }
    />
  );
}
