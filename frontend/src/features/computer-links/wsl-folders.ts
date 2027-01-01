import { toast } from "react-toastify";

import { engineCall, openFolder } from "@/features/local-engine";
import type { WslFolder } from "@/features/local-engine/types";
import { useLiveAnswer } from "@/shared/hooks/use-live-answer";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { askPageFolder } from "@/shared/lib/page-folder-picker";
import { isPairedBrowser } from "@/shared/lib/runtime-env";

import { wslBridge } from "./wsl-bridge";

/** The Linux system in WSL that holds the folder, or null for each other folder. Only the engine in it can use the folder. */
export const wslSystem = (folder: string): string | null =>
  /^\\\\wsl(?:\.localhost|\$)\\+([^\\/]+)/i.exec(folder.replaceAll("/", "\\"))?.[1] ?? null;

/** Makes the folder ready in its Linux system. `environmentId` is for a folder of Windows that this Linux system must use. */
export const openWslFolder = (folder: string, environmentId?: string) =>
  engineCall<WslFolder>("sshComputers", "openWslFolder", { folder, ...(environmentId && { environmentId }) });

/**
 * Opens the folder window for a place that `reader` opens: the engine, or Skynet on this computer. A folder of a Linux
 * system that the reader cannot open shows `refusal` and gives null. Skynet can open the system that runs the engine.
 * A paired browser looks for the folder in the page.
 */
export async function pickOwnFolder(
  signal: AbortSignal,
  refusal: MessageKey = "computer_links.wsl.windows_folder",
  reader: "engine" | "computer" = "engine",
): Promise<string | null> {
  if (isPairedBrowser()) return askPageFolder(signal, openFolder);
  const path = (await window.skynetDesktop?.pickFolder?.(undefined, reader)) ?? null;
  const system = path === null ? null : wslSystem(path);
  if (system === null || signal.aborted) return path;
  if (reader === "computer") {
    const state = await wslBridge()
      ?.state()
      .catch(() => null);
    if (signal.aborted || state?.running?.toLowerCase() === system.toLowerCase()) return path;
  }
  toast.error(msg(refusal));
  return null;
}

/** `pickOwnFolder` for a component. `target` names the chat and the value that the folder goes to (see `useLiveAnswer`). */
export function useOwnFolderPicker(target?: string) {
  const ask = useLiveAnswer(target);
  return (refusal?: MessageKey, reader?: "engine" | "computer") =>
    ask((signal) => pickOwnFolder(signal, refusal, reader));
}
