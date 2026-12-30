"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { cn } from "@/shared/lib/utils";
import { CheckCircle, MinusCircle, Target } from "@/shared/ui/icons";
import type { IssueState } from "../types";

export const text = screenText("issues");

export function stateName(state: IssueState) {
  return state.name || text(`state_${state.reason ?? state.category}`);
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

export function LabelName({ name, color }: { name: string; color: string }) {
  return (
    <span className="inline-flex min-w-0 items-center gap-1.5">
      <span aria-hidden className="size-2 shrink-0" style={{ backgroundColor: color }} />
      <bdi className="truncate">{name}</bdi>
    </span>
  );
}
