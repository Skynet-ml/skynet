"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { useLiveAnswer } from "@/shared/hooks/use-live-answer";
import { usePairedBrowser } from "@/shared/hooks/use-paired-browser";
import { msg } from "@/shared/lib/messages";
import { askPageFolder } from "@/shared/lib/page-folder-picker";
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
async function pickPath(kind: PathKind, reader: PathReader = "engine", forChats = false): Promise<string | null> {
  const desktop = window.skynetDesktop;
  try {
    // Only this dialog records the folder, and the backend refuses a folder that is not recorded.
    if (forChats) return (await desktop?.pickFolder?.(undefined, reader)) ?? null;
    return (await desktop?.pickPath?.(kind, reader)) ?? null;
  } catch (error) {
    showPathError(error);
    return null;
  }
}

/**
 * The Finder picker of the Mac app. Null in a browser, where the user types the path. A paired browser picks a folder
 * in the page, and has no picker for a file. `take` is for a folder that the chats must reach: it makes the folder of a
 * paired browser ready, and the Mac app then uses the dialog that records the pick. A pick is null when `value`, the
 * path that it replaces, changed since the question.
 */
export function usePathPicker(
  kind: PathKind,
  take?: (folder: string) => Promise<string>,
  value?: string,
): ((kind: PathKind, reader?: PathReader) => Promise<string | null>) | null {
  const ask = useLiveAnswer(value);
  const paired = usePairedBrowser();
  // The bridge is on `window`, so read it after mount to keep the server render the same.
  const [bridge, setBridge] = React.useState(false);
  React.useEffect(() => setBridge(typeof window.skynetDesktop?.pickPath === "function"), []);
  if (paired) return kind === "folder" ? () => ask((signal) => askPageFolder(signal, take)) : null;
  return bridge ? (...args) => ask(() => pickPath(...args, Boolean(take))) : null;
}

/** The button beside a path field that picks its path in Finder. */
export function PathPickerButton({
  kind,
  reader,
  disabled,
  take,
  value,
  onPick,
}: {
  kind: PathKind;
  /** The engine, if not set. */
  reader?: PathReader;
  disabled?: boolean;
  /** Set it when the chats must reach the folder. In a paired browser it makes the folder ready, and gives its path. */
  take?: (folder: string) => Promise<string>;
  /** The path that the pick replaces. A pick for an older one is dropped. */
  value?: string;
  onPick: (path: string) => void;
}) {
  const pick = usePathPicker(kind, take, value);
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
