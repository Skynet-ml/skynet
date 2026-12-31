"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { setDevicePrefs } from "@/shared/lib/device-prefs";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { CaretDown, CaretUp, SlidersHorizontal } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { Switch } from "@/shared/ui/primitives/switch";
import { TooltipButton } from "@/shared/ui/tooltip-button";

import { formatItems, moveItem, showItem, type DetailsItem, type DetailsItemId } from "../lib/items";

export const ITEM_LABELS: Record<DetailsItemId, MessageKey> = {
  workspace: "sidebar.chats.group_folder",
  openIn: "shared.file.open_editor",
  actions: "project_actions.title",
  branch: "agent.branch.label",
  gitActions: "chat_details.git_actions",
  repositories: "agent.workspace.repositories",
  changes: "optimization.blackbox.best.view_diff",
  servers: "chat_details.servers",
  automations: "chat_schedule.all",
  lineage: "chat_details.lineage",
  sideChats: "side_chats.title",
  tasks: "agent.cli.todos",
  usage: "settings.tab.usage",
  context: "agent.session.context",
  machine: "diagnostics.computer",
};

/** A place in the window, such as the pointer at a right-click. */
export interface MenuPoint {
  readonly x: number;
  readonly y: number;
}

/** Chooses what the Details tab shows, and in which order. A right-click opens it at the pointer: `point`. */
export function ItemsMenu({
  items,
  point,
  onPoint,
}: {
  items: readonly DetailsItem[];
  point: MenuPoint | null;
  onPoint: (point: MenuPoint | null) => void;
}) {
  const [open, setOpen] = React.useState(false);
  const pointer = React.useMemo(
    () => ({ current: { getBoundingClientRect: () => new DOMRect(point?.x, point?.y, 0, 0) } }),
    [point],
  );
  const save = (next: readonly DetailsItem[]) => setDevicePrefs({ chatDetails: formatItems(next) });
  const title = msg("chat_details.choose");
  return (
    <Popover
      open={open || point !== null}
      onOpenChange={(next) => {
        setOpen(next);
        onPoint(null);
      }}
    >
      {point && <PopoverPrimitive.Anchor virtualRef={pointer} />}
      <TooltipButton tooltip={title}>
        <PopoverTrigger asChild>
          <Button type="button" variant="ghost" size="icon-xs" aria-label={title}>
            <SlidersHorizontal className="size-3.5" aria-hidden="true" />
          </Button>
        </PopoverTrigger>
      </TooltipButton>
      <PopoverContent align={point ? "start" : "end"} className="w-72 p-2" aria-label={title}>
        <ul className="flex max-h-80 flex-col overflow-y-auto">
          {items.map(({ id, shown }, index) => {
            const label = msg(ITEM_LABELS[id]);
            return (
              <li key={id} data-item={id} className="flex h-9 items-center gap-1 ps-2 pe-1 text-sm">
                <span className="min-w-0 flex-1 truncate">{label}</span>
                {([-1, 1] as const).map((by) => {
                  const Icon = by < 0 ? CaretUp : CaretDown;
                  return (
                    <Button
                      key={by}
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      aria-label={`${msg(by < 0 ? "sidebar.chats.move_up" : "sidebar.chats.move_down")}: ${label}`}
                      disabled={index + by < 0 || index + by >= items.length}
                      onClick={() => save(moveItem(items, id, by))}
                    >
                      <Icon className="size-3.5" aria-hidden="true" />
                    </Button>
                  );
                })}
                <Switch
                  aria-label={label}
                  checked={shown}
                  onCheckedChange={(on) => save(showItem(items, id, on))}
                  className="ms-2"
                />
              </li>
            );
          })}
        </ul>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="mt-1 w-full"
          disabled={formatItems(items) === ""}
          onClick={() => setDevicePrefs({ chatDetails: "" })}
        >
          {msg("chat_details.reset")}
        </Button>
      </PopoverContent>
    </Popover>
  );
}
