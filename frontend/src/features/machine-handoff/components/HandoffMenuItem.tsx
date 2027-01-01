"use client";

import { msg } from "@/shared/lib/messages";
import type { ComponentProps } from "react";

import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
} from "@/shared/ui/compact-popover-menu";
import { Devices } from "@/shared/ui/icons";

/** The row in the menu of a chat in the sidebar. It opens the move dialog. */
export function HandoffMenuItem(props: Omit<ComponentProps<"button">, "children" | "className">) {
  return (
    <button type="button" {...props} className={COMPACT_POPOVER_ITEM_CLASS}>
      <Devices className={COMPACT_POPOVER_ICON_CLASS} aria-hidden="true" />
      <span className="flex-1 text-start">{msg("machine_handoff.menu")}</span>
    </button>
  );
}
