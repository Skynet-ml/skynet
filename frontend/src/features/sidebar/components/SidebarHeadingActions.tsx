"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  ArrowCounterClockwise,
  ArrowsDownUp,
  CalendarBlank,
  CalendarDots,
  ChartLineUp,
  CheckCircle,
  CircleNotch,
  Clock,
  ClockCountdown,
  Folder,
  HandPointing,
  Lightning,
  ListBullets,
  Plus,
  Pulse,
  Repeat,
  Rows,
  SortAscending,
  SortDescending,
  TextAa,
  User,
  UserCircle,
  Users,
  XCircle,
} from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { sentenceCase } from "@/shared/lib/formatters";
import { isGeneralistAgentEnabled, newRunHref } from "@/shared/lib/generalist-flag";
import { msg } from "@/shared/lib/messages";
import { TERMS } from "@/shared/lib/terms";
import { Button } from "@/shared/ui/primitives/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { DEFAULT_RUN_VIEW, isDefaultRunView, isFiltered, type RunView } from "../lib/run-view";
import {
  CONTEXT_MENU_PARTS,
  DROPDOWN_MENU_PARTS,
  GroupMenuButton,
  GroupNewButton,
  menuAction,
  menuChoice,
  menuSubmenu,
  SidebarGroupHeader,
  VIEW_MENU_CLASS,
  type MenuParts,
} from "./WorkspaceGroupHeader";

type MenuIcon = React.ComponentType<{ className?: string }>;
type Option<T> = { value: T; label: string; Icon: MenuIcon };

/**
 * Render the Optimizations view options: the same rows, icons and order as the
 * Chats view menu. The heading's filter button and its right-click menu show them.
 *
 * Args:
 *   P: The menu kind's parts.
 *   view: The view now.
 *   onChange: Called with the view the user picks.
 */
export function runViewMenuItems(P: MenuParts, view: RunView, onChange: (next: RunView) => void) {
  const change = (patch: Partial<RunView>) => onChange({ ...view, ...patch });
  const all = msg("sidebar.filter.all");
  const groupBys: ReadonlyArray<Option<RunView["organize"]>> = [
    { value: "recent", label: msg("sidebar.chats.organize_recent"), Icon: CalendarDots },
    { value: "workspace", label: msg("sidebar.chats.organize_workspace"), Icon: Folder },
  ];
  // "Recent" sorts by the created date.
  const sorts: ReadonlyArray<Option<RunView["sort"]>> = [
    { value: "recent", label: msg("sidebar.filter.sort.recent"), Icon: CalendarBlank },
    { value: "name", label: msg("sidebar.filter.sort.name"), Icon: TextAa },
  ];
  const directions: ReadonlyArray<Option<RunView["direction"]>> = [
    { value: "desc", label: msg("sidebar.chats.sort_desc"), Icon: SortDescending },
    { value: "asc", label: msg("sidebar.chats.sort_asc"), Icon: SortAscending },
  ];
  const activities: ReadonlyArray<Option<RunView["activity"]>> = [
    { value: "all", label: msg("sidebar.filter.activity.all"), Icon: ListBullets },
    { value: "7", label: msg("sidebar.filter.activity.7"), Icon: ClockCountdown },
    { value: "30", label: msg("sidebar.filter.activity.30"), Icon: ClockCountdown },
    { value: "90", label: msg("sidebar.filter.activity.90"), Icon: ClockCountdown },
  ];
  const owners: ReadonlyArray<Option<RunView["owner"]>> = [
    { value: "all", label: all, Icon: ListBullets },
    { value: "mine", label: msg("sidebar.filter.owner.mine"), Icon: UserCircle },
    { value: "shared", label: msg("sidebar.filter.owner.shared"), Icon: Users },
  ];
  const statuses: ReadonlyArray<Option<RunView["status"]>> = [
    { value: "all", label: all, Icon: ListBullets },
    { value: "active", label: msg("sidebar.filter.status.active"), Icon: CircleNotch },
    { value: "success", label: msg("sidebar.filter.status.success"), Icon: CheckCircle },
    { value: "stopped", label: msg("sidebar.filter.status.stopped"), Icon: XCircle },
  ];
  const automations: ReadonlyArray<Option<RunView["automation"]>> = [
    { value: "all", label: all, Icon: ListBullets },
    { value: "automated", label: msg("sidebar.filter.automation.automated"), Icon: Lightning },
    { value: "manual", label: msg("sidebar.filter.automation.manual"), Icon: HandPointing },
  ];
  /** Render the choices of one view setting, with a check on the chosen one. */
  const choices = <K extends keyof RunView>(key: K, options: ReadonlyArray<Option<RunView[K]>>) =>
    options.map((o) =>
      menuChoice(
        P,
        `${key}-${o.value}`,
        o.label,
        o.value === view[key],
        () => change({ [key]: o.value } as Partial<RunView>),
        false,
        o.Icon,
      ),
    );
  return (
    <>
      {menuSubmenu(
        P,
        Rows,
        msg("sidebar.chats.group_by"),
        groupBys.find((o) => o.value === view.organize)?.label ?? null,
        choices("organize", groupBys),
      )}
      {menuSubmenu(
        P,
        ArrowsDownUp,
        msg("sidebar.chats.sort_label"),
        null,
        <>
          {sorts.map((o) =>
            menuChoice(
              P,
              `sort-${o.value}`,
              o.label,
              o.value === view.sort,
              // Names start at A and dates at the newest, as in the Chats menu.
              () => change({ sort: o.value, direction: o.value === "name" ? "asc" : "desc" }),
              false,
              o.Icon,
            ),
          )}
          {/* The server pages runs newest first, so oldest first would order only the loaded ones. */}
          {view.sort === "name" && (
            <>
              <P.Separator />
              {choices("direction", directions)}
            </>
          )}
        </>,
      )}
      {menuSubmenu(P, Clock, msg("sidebar.filter.activity"), null, choices("activity", activities))}
      {menuSubmenu(P, User, msg("sidebar.filter.owner"), null, choices("owner", owners))}
      {menuSubmenu(P, Pulse, msg("sidebar.filter.status"), null, choices("status", statuses))}
      {menuSubmenu(
        P,
        Repeat,
        msg("sidebar.filter.automation"),
        null,
        choices("automation", automations),
      )}
      <P.Separator />
      {menuAction(
        P,
        "reset",
        ArrowCounterClockwise,
        msg("sidebar.chats.reset_defaults"),
        () => onChange(DEFAULT_RUN_VIEW),
        { disabled: isDefaultRunView(view) },
      )}
    </>
  );
}

/**
 * The Optimizations heading's filter and sort button. It looks and acts as a
 * Chats group's filter button: hidden until the heading has the pointer, and
 * kept in sight in the primary color while a filter narrows the list.
 */
export function SidebarFilterMenu({
  view,
  onChange,
}: {
  view: RunView;
  onChange: (next: RunView) => void;
}) {
  return (
    <GroupMenuButton
      label={msg("sidebar.filter.button")}
      active={isFiltered(view)}
      className={VIEW_MENU_CLASS}
    >
      {runViewMenuItems(DROPDOWN_MENU_PARTS, view, onChange)}
    </GroupMenuButton>
  );
}

/**
 * The Optimizations section heading. It is a Chats group heading: the same
 * type, icon, caret, hover and right-click menu. The sidebar shows it only
 * when the user has runs or an owner filter that can hide them; an empty list shows only
 * its empty state, as the Chats list does.
 *
 * Args:
 *   view: The list's view now.
 *   onViewChange: Called with the view the user picks.
 *   open: Whether the section shows its runs.
 *   onToggle: Called when the user opens or closes the section.
 */
export function RunsSectionHeader({
  view,
  onViewChange,
  open,
  onToggle,
}: {
  view: RunView;
  onViewChange: (next: RunView) => void;
  open: boolean;
  onToggle: () => void;
}) {
  const router = useRouter();
  return (
    <SidebarGroupHeader
      label={msg("sidebar.runs_heading")}
      icon={ChartLineUp}
      open={open}
      onToggle={onToggle}
      // The Chats list's first heading sits this close to the mode switch too.
      className="mt-2"
      menu={runViewMenuItems(CONTEXT_MENU_PARTS, view, onViewChange)}
      actions={
        <>
          <SidebarFilterMenu view={view} onChange={onViewChange} />
          <GroupNewButton
            label={sentenceCase(TERMS.notificationNewOpt)}
            onClick={() => router.push("/submit")}
          />
        </>
      }
    />
  );
}

const NAV_ROW_CLASS =
  "flex cursor-pointer items-center rounded-lg text-sm font-medium text-sidebar-foreground transition-colors duration-150 hover:bg-sidebar-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/**
 * The sidebar's first row, above the pages, as in the Claude app: "New chat"
 * and a plus. The label opens a new chat, where a new optimization also
 * starts. The plus opens a menu beside the row with New chat and New
 * optimization (the submit page). With the agent off the row is one button
 * that says New optimization and opens the submit page. The collapsed rail
 * shows only the plus, named by a tooltip.
 */
export function NewChatNavItem({
  collapsed,
  tooltipSide,
}: {
  collapsed: boolean;
  tooltipSide: "left" | "right";
}) {
  const router = useRouter();
  const agent = isGeneralistAgentEnabled();
  const newChat = msg("auto.features.agent.panel.components.conversationdrawer.new_chat");
  const newOptimization = sentenceCase(TERMS.notificationNewOpt);
  // With the agent off the row opens the submit page, so it says so.
  const label = agent ? newChat : newOptimization;
  const openNew = () => router.push(newRunHref());
  const icon = (
    <span aria-hidden="true" className="flex size-6 shrink-0 items-center justify-center">
      <Plus className="size-4" />
    </span>
  );
  const rail = (
    <button
      type="button"
      aria-label={label}
      onClick={agent ? undefined : openNew}
      data-setup="new-chat"
      className={cn(NAV_ROW_CLASS, "group sidebar-collapse-in justify-center p-2")}
    >
      {icon}
    </button>
  );
  const railTip = <TooltipContent side={tooltipSide}>{label}</TooltipContent>;
  const row = (
    <button
      type="button"
      onClick={openNew}
      data-setup="new-chat"
      className={cn(
        NAV_ROW_CLASS,
        "group min-h-[44px] min-w-0 flex-1 justify-between gap-2.5 ps-2.5 pe-1.5 lg:min-h-9",
      )}
    >
      <span className="sidebar-expand-in truncate">{label}</span>
      {!agent && icon}
    </button>
  );
  if (!agent) {
    if (!collapsed) return row;
    return (
      <Tooltip>
        <TooltipTrigger asChild>{rail}</TooltipTrigger>
        {railTip}
      </Tooltip>
    );
  }
  const P = DROPDOWN_MENU_PARTS;
  return (
    <DropdownMenu>
      {collapsed ? (
        <Tooltip>
          <TooltipTrigger asChild>
            <DropdownMenuTrigger asChild>{rail}</DropdownMenuTrigger>
          </TooltipTrigger>
          {railTip}
        </Tooltip>
      ) : (
        <div className="flex items-center gap-0.5">
          {row}
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label={msg("sidebar.new_menu.more")}
              className="sidebar-expand-in size-9 shrink-0 rounded-lg text-muted-foreground hover:bg-sidebar-accent/50 hover:text-foreground data-[state=open]:bg-sidebar-accent/50 data-[state=open]:text-foreground max-lg:size-11"
            >
              <Plus className="size-4" aria-hidden="true" />
            </Button>
          </DropdownMenuTrigger>
        </div>
      )}
      <DropdownMenuContent side={tooltipSide} align="start" className={VIEW_MENU_CLASS}>
        {menuAction(P, "chat", Plus, newChat, openNew)}
        {menuAction(P, "optimization", ChartLineUp, newOptimization, () => router.push("/submit"))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
