"use client";

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { wslBridge } from "./wsl-bridge";

/** Says that a list is the one of Windows, while the engine runs the chats in Linux. */
export function WindowsSetupNote() {
  const [inLinux, setInLinux] = React.useState(false);
  React.useEffect(() => {
    let live = true;
    wslBridge()
      ?.state()
      .then((state) => live && setInLinux(!!state?.running))
      // Without an answer the list shows as before.
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  return inLinux ? (
    <p role="note" className="text-sm text-muted-foreground">
      {msg("computer_links.wsl_only.windows_list")}
    </p>
  ) : null;
}
