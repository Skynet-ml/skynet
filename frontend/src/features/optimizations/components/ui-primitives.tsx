"use client";

import { Brain } from "@/shared/ui/icons";
import { formatMsg } from "@/shared/lib/messages";
import { effortLabel } from "@/shared/lib/model-efforts";

function reasoningEffortLabel(value: string | null | undefined): string | null {
  if (!value) return null;
  return effortLabel(value.toLowerCase());
}

export function ReasoningPill({
  value,
  size = "xs",
}: {
  value: string | null | undefined;
  size?: "xs" | "sm";
}) {
  const label = reasoningEffortLabel(value);
  if (!label) return null;
  const sizing =
    size === "sm" ? "gap-1 px-1.5 py-0.5 text-[10px]" : "gap-0.5 px-1 py-0.5 text-[9px]";
  const iconSize = size === "sm" ? "size-3" : "size-2.5";
  return (
    <span
      className={`shrink-0 inline-flex items-center rounded bg-muted/50 font-semibold text-muted-foreground/80 ${sizing}`}
      title={formatMsg("optimizations.reasoning_effort.tooltip", { label })}
    >
      <Brain className={iconSize} />
      {label}
    </span>
  );
}
