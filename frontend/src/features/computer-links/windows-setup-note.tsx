"use client";

import { msg } from "@/shared/lib/messages";
import { useEngineInLinux } from "./wsl-bridge";

/** Says that a list is the one of Windows, while the engine runs the chats in Linux. */
export function WindowsSetupNote() {
  return useEngineInLinux() ? (
    <p role="note" className="text-sm text-muted-foreground">
      {msg("computer_links.wsl_only.windows_list")}
    </p>
  ) : null;
}
