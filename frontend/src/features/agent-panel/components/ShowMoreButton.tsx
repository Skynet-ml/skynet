"use client";

import { msg } from "@/shared/lib/messages";

/** The control that opens and folds a long text or list. */
export function ShowMoreButton({ expanded, label, onClick }: { expanded: boolean; label: string; onClick: () => void }) {
  return (
    <button
      type="button"
      aria-expanded={expanded}
      onClick={onClick}
      className="cursor-pointer self-start text-[0.6875rem] text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
    >
      {expanded ? msg("shared.agent.show_less") : label}
    </button>
  );
}
