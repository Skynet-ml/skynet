import { engineCall } from "@/features/local-engine";
import type { WslFolder } from "@/features/local-engine/types";

/** The Linux system in WSL that holds the folder, or null for each other folder. Only the engine in it can use the folder. */
export const wslSystem = (folder: string): string | null =>
  /^\\\\wsl(?:\.localhost|\$)\\+([^\\/]+)/i.exec(folder.replaceAll("/", "\\"))?.[1] ?? null;

/** Makes the folder ready in its Linux system. `environmentId` is for a folder of Windows that this Linux system must use. */
export const openWslFolder = (folder: string, environmentId?: string) =>
  engineCall<WslFolder>("sshComputers", "openWslFolder", { folder, ...(environmentId && { environmentId }) });
