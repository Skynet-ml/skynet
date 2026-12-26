"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { FolderOpen } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

export type PathKind = "file" | "folder";

/** Open Finder and return the picked path, or null when the user cancels or Finder fails. */
async function pickPath(kind: PathKind): Promise<string | null> {
  try {
    return (await window.skynetDesktop?.pickPath?.(kind)) ?? null;
  } catch {
    toast.error(msg("shared.path.pick_failed"));
    return null;
  }
}

/** The Finder picker of the Mac app. Null in a browser, where the user types the path. */
export function usePathPicker(): typeof pickPath | null {
  // The bridge is on `window`, so read it after mount to keep the server render the same.
  const [bridge, setBridge] = React.useState(false);
  React.useEffect(() => setBridge(typeof window.skynetDesktop?.pickPath === "function"), []);
  return bridge ? pickPath : null;
}

/** The button beside a path field that picks its path in Finder. */
export function PathPickerButton({
  kind,
  disabled,
  onPick,
}: {
  kind: PathKind;
  disabled?: boolean;
  onPick: (path: string) => void;
}) {
  const pick = usePathPicker();
  if (!pick) return null;
  const label = msg(kind === "file" ? "shared.path.choose_file" : "shared.path.choose_folder");
  return (
    <TooltipButton tooltip={label} side="top">
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        className="text-muted-foreground hover:text-foreground"
        aria-label={label}
        disabled={disabled}
        onClick={async () => {
          const path = await pick(kind);
          if (path) onPick(path);
        }}
      >
        <FolderOpen className="size-4 group-hover/btn:scale-110" aria-hidden />
      </Button>
    </TooltipButton>
  );
}
