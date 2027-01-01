"use client";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CheckCircle, MinusCircle, Target } from "@/shared/ui/icons";
import type { IssueState } from "../types";


export function stateName(state: IssueState) {
  return state.name || msg(`issues.state_${state.reason ?? state.category}`);
}

export function StateIcon({ state, className }: { state: IssueState; className?: string }) {
  const [Glyph, color] =
    state.category === "open"
      ? [Target, "text-[var(--success)]"]
      : state.reason === "not-planned"
        ? [MinusCircle, "text-muted-foreground"]
        : [CheckCircle, "text-[var(--status-success)]"];
  return (
    <Glyph
      role="img"
      aria-label={stateName(state)}
      className={cn("size-4 shrink-0", color, className)}
    />
  );
}
