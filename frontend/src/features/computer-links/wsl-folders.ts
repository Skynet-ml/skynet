import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import type { WslFolder } from "@/features/local-engine/types";
import { msg, type MessageKey } from "@/shared/lib/messages";

/** The Linux system in WSL that holds the folder, or null for each other folder. Only the engine in it can use the folder. */
export const wslSystem = (folder: string): string | null =>
  /^\\\\wsl(?:\.localhost|\$)\\+([^\\/]+)/i.exec(folder.replaceAll("/", "\\"))?.[1] ?? null;

/** Makes the folder ready in its Linux system. `environmentId` is for a folder of Windows that this Linux system must use. */
export const openWslFolder = (folder: string, environmentId?: string) =>
  engineCall<WslFolder>("sshComputers", "openWslFolder", { folder, ...(environmentId && { environmentId }) });

/**
 * Opens the folder window for a place that Skynet on this computer reads itself. A folder in Linux shows `refusal`
 * and gives null.
 */
export async function pickOwnFolder(refusal: MessageKey = "computer_links.wsl.windows_folder"): Promise<string | null> {
  const path = (await window.skynetDesktop?.pickFolder?.(undefined, "computer")) ?? null;
  if (path === null || wslSystem(path) === null) return path;
  toast.error(msg(refusal));
  return null;
}
