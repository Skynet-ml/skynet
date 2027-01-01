"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { FolderOpen } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { TooltipButton } from "@/shared/ui/tooltip-button";

export type PathKind = "file" | "folder";
/**
 * Who opens the path: the chat engine, which can run in WSL and then needs the Linux name, or Skynet on this
 * computer. The desktop app names the path for that reader.
 */
export type PathReader = "engine" | "computer";

/** Say why the desktop app gave no path. Its reason is in English, so only the kind of the reason shows. */
export function showPathError(error: unknown) {
  const linux = error instanceof Error && error.message.includes("does not see this path");
  toast.error(msg(linux ? "shared.path.not_in_linux" : "shared.path.pick_failed"));
}

/** Open Finder and return the picked path, or null when the user cancels or Finder fails. */
async function pickPath(kind: PathKind, reader: PathReader = "engine"): Promise<string | null> {
  try {
    return (await window.skynetDesktop?.pickPath?.(kind, reader)) ?? null;
  } catch (error) {
    showPathError(error);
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
  reader,
  disabled,
  onPick,
}: {
  kind: PathKind;
  /** The engine, if not set. */
  reader?: PathReader;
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
          const path = await pick(kind, reader);
          if (path) onPick(path);
        }}
      >
        <FolderOpen className="size-4 group-hover/btn:scale-110" aria-hidden />
      </Button>
    </TooltipButton>
  );
}
