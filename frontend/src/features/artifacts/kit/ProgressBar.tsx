"use client";

/** The kit's progress bar (SKY-1054): how many rows have a label, and the current row's place. */

import { formatMsg, msg } from "@/shared/lib/messages";
import { Check } from "@/shared/ui/icons";

import type { KitState } from "./ComponentView";

/**
 * Show the labeling progress.
 *
 * Args:
 *   kit: The view's state.
 */
export function ProgressBar({ kit }: { kit: KitState }) {
  // The dataset's count, not the loaded rows: the view loads only the first rows of a large
  // dataset, and the rows it did not load still need a label.
  const total = kit.data.total;
  const done = kit.labeledCount;
  // Round down, so 100% shows only when every row has a label.
  const percent = total ? Math.floor((done / total) * 100) : 0;
  const label = formatMsg("artifacts.kit.progress.count", { done, total });
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
        <span>{label}</span>
        {kit.current && (
          // The row's own number, as in the row viewer and the table, so a filter never changes it.
          <span>{formatMsg("artifacts.kit.progress.position", { n: kit.current.id + 1, total: kit.data.total })}</span>
        )}
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={done}
        className="h-1.5 overflow-hidden rounded-full bg-muted"
      >
        <div className="h-full rounded-full bg-primary transition-[width]" style={{ width: `${percent}%` }} />
      </div>
      {total > 0 && done === total && (
        <p role="status" className="flex items-center gap-1.5 text-xs font-medium text-foreground">
          <Check className="size-3.5" aria-hidden />
          {msg("artifacts.kit.progress.all_done")}
        </p>
      )}
    </div>
  );
}
