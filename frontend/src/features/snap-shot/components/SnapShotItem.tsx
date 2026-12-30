"use client";

import { msg } from "@/shared/lib/messages";
import { Crosshair } from "@/shared/ui/icons";
import { DropdownMenuItem } from "@/shared/ui/primitives/dropdown-menu";
import { ShortcutKeys } from "./ShortcutKeys";

/** The row of the composer's add menu that opens the window choice. */
export function SnapShotItem({ shortcut, onOpen }: { shortcut?: string; onOpen: () => void }) {
  return (
    <DropdownMenuItem onSelect={onOpen}>
      <Crosshair className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="flex-1">{msg("snap_shot.take")}</span>
      {shortcut && <ShortcutKeys shortcut={shortcut} />}
    </DropdownMenuItem>
  );
}
