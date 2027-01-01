import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";

/** A value with its copy button. It reads left to right in every language. */
export function CopyLine({
  text,
  ariaLabel = msg("settings.api.copy"),
  children = text,
}: {
  text: string;
  ariaLabel?: string;
  /** How the value shows, when that is not the plain text. */
  children?: React.ReactNode;
}) {
  return (
    <div dir="ltr" className="flex items-center gap-2 rounded-lg bg-muted/40 py-1 ps-3 pe-1">
      <code className="min-w-0 flex-1 break-all font-mono text-xs text-foreground">{children}</code>
      <CopyButton
        text={text}
        ariaLabel={ariaLabel}
        copiedAriaLabel={msg("settings.api.copied")}
        className="shrink-0"
      />
    </div>
  );
}
