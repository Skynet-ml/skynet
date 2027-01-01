"use client";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";

/** Says that the pairing link of this browser cannot change the settings of the computer. */
export function ReadOnlyNote() {
  if (usePairedMay("POST /local/engine/v1/projects/changeCloneSettings")) return null;
  return (
    <p role="status" className="mb-4 rounded-lg bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
      {msg("phone_access.read_only.settings")}
    </p>
  );
}
