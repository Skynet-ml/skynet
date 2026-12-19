"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import { CaretRight, Check, FunnelSimple, NotePencil } from "@/shared/ui/icons";
import { cn } from "@/shared/lib/utils";
import { sentenceCase } from "@/shared/lib/formatters";
import { isGeneralistAgentEnabled, newRunHref } from "@/shared/lib/generalist-flag";
import { msg } from "@/shared/lib/messages";
import { TERMS } from "@/shared/lib/terms";
import { Button } from "@/shared/ui/primitives/button";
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
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { DEFAULT_RUN_VIEW, isFiltered, type RunView } from "../lib/run-view";

interface ViewRow {
  key: keyof RunView;
  label: string;
  options: Array<{ value: string; label: string }>;
}

function viewRows(): ViewRow[] {
  return [
    {
      key: "owner",
      label: msg("sidebar.filter.owner"),
      options: [
        { value: "all", label: msg("sidebar.filter.all") },
        { value: "mine", label: msg("sidebar.filter.owner.mine") },
        { value: "shared", label: msg("sidebar.filter.owner.shared") },
      ],
    },
    {
      key: "activity",
      label: msg("sidebar.filter.activity"),
      options: [
        { value: "all", label: msg("sidebar.filter.activity.all") },
        { value: "7", label: msg("sidebar.filter.activity.7") },
        { value: "30", label: msg("sidebar.filter.activity.30") },
        { value: "90", label: msg("sidebar.filter.activity.90") },
      ],
    },
    {
      key: "status",
      label: msg("sidebar.filter.status"),
      options: [
        { value: "all", label: msg("sidebar.filter.all") },
        { value: "active", label: msg("sidebar.filter.status.active") },
        { value: "success", label: msg("sidebar.filter.status.success") },
        { value: "stopped", label: msg("sidebar.filter.status.stopped") },
      ],
    },
    {
      key: "automation",
      label: msg("sidebar.filter.automation"),
      options: [
        { value: "all", label: msg("sidebar.filter.all") },
        { value: "automated", label: msg("sidebar.filter.automation.automated") },
        { value: "manual", label: msg("sidebar.filter.automation.manual") },
      ],
    },
    {
      key: "sort",
      label: msg("sidebar.filter.sort"),
      options: [
        { value: "recent", label: msg("sidebar.filter.sort.recent") },
        { value: "name", label: msg("sidebar.filter.sort.name") },
      ],
    },
    {
      key: "organize",
      label: msg("sidebar.chats.organize"),
      options: [
        { value: "recent", label: msg("sidebar.chats.organize_recent") },
        { value: "workspace", label: msg("sidebar.chats.organize_workspace") },
      ],
    },
  ];
}

/**
 * The sidebar's filter button: each row names a setting and its current value
 * and opens a submenu of choices. Filters sit above a separator, sorting below
 * it. A dot on the button marks an active filter.
 */
export function SidebarFilterMenu({
  view,
  onChange,
}: {
  view: RunView;
  onChange: (next: RunView) => void;
}) {
  const filtered = isFiltered(view);
  const rows = viewRows();
  const label = msg("sidebar.filter.button");

  const renderRow = (row: ViewRow) => {
    const current = row.options.find((o) => o.value === view[row.key]);
    return (
      <DropdownMenuSub key={row.key}>
        <DropdownMenuSubTrigger className="text-[0.8125rem]">
          <span className="flex-1 text-foreground/80">{row.label}</span>
          <span className="text-muted-foreground">{current?.label}</span>
          <CaretRight
            className="size-3 text-muted-foreground/70 rtl:-scale-x-100"
            aria-hidden="true"
          />
        </DropdownMenuSubTrigger>
        <DropdownMenuSubContent className="min-w-40">
          {row.options.map((option) => {
            const selected = option.value === view[row.key];
            return (
              <DropdownMenuItem
                key={option.value}
                className="text-[0.8125rem]"
                onSelect={(e) => {
                  // Keep the menu open so several settings can change in one go.
                  e.preventDefault();
                  onChange({ ...view, [row.key]: option.value });
                }}
              >
                <span className="flex-1">{option.label}</span>
                <Check
                  className={cn("size-3.5 text-primary", !selected && "invisible")}
                  aria-hidden="true"
                />
              </DropdownMenuItem>
            );
          })}
        </DropdownMenuSubContent>
      </DropdownMenuSub>
    );
  };

  return (
    <DropdownMenu>
      <Tooltip>
        <TooltipTrigger asChild>
          <DropdownMenuTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label={label}
              className="relative text-muted-foreground hover:text-foreground data-[state=open]:bg-sidebar-accent/50 data-[state=open]:text-foreground"
            >
              <FunnelSimple className="size-3.5" aria-hidden="true" />
              {filtered && (
                <span
                  aria-hidden="true"
                  className="absolute end-0.5 top-0.5 size-1.5 rounded-full bg-primary-fill"
                />
              )}
            </Button>
          </DropdownMenuTrigger>
        </TooltipTrigger>
        <TooltipContent side="bottom">{label}</TooltipContent>
      </Tooltip>
      <DropdownMenuContent align="end" className="w-60">
        {rows.slice(0, 4).map(renderRow)}
        <DropdownMenuSeparator />
        {rows.slice(4).map(renderRow)}
        {(filtered || view.sort !== "recent" || view.organize !== "recent") && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-[0.8125rem] text-muted-foreground"
              onSelect={() => onChange(DEFAULT_RUN_VIEW)}
            >
              {msg("sidebar.filter.reset")}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * Header button that opens a new chat: a new optimization starts in a chat,
 * so the optimizations list offers the same New chat as the Chats list. With
 * the agent off it is a New optimization button that opens the submit page.
 */
export function NewChatButton() {
  const router = useRouter();
  // With the agent off the button opens the submit page, so it says so.
  const label = isGeneralistAgentEnabled()
    ? msg("auto.features.agent.panel.components.conversationdrawer.new_chat")
    : sentenceCase(TERMS.notificationNewOpt);
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          autoTooltip={false}
          aria-label={label}
          onClick={() => router.push(newRunHref())}
          data-setup="new-chat"
          className="text-muted-foreground hover:text-foreground"
        >
          <NotePencil className="size-3.5" aria-hidden="true" />
        </Button>
      </TooltipTrigger>
      <TooltipContent side="bottom">{label}</TooltipContent>
    </Tooltip>
  );
}

/**
 * The new-run entry of the collapsed rail. The lists, with their own New chat
 * button, are hidden in the rail, so the rail needs one in every flag state.
 */
export function RailNewChatButton({ collapsed }: { collapsed: boolean }) {
  if (!collapsed) return null;
  return (
    <div className="flex justify-center">
      <NewChatButton />
    </div>
  );
}
