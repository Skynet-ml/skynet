"use client";

/** The kit's progress bar (SKY-1054): how many rows have a label, and the current row's place. */

import { AnimatePresence } from "motion/react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { DrawnCheck } from "@/shared/ui/icon-swap";
import { TaskProgress } from "@/shared/ui/task-progress";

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
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs tabular-nums text-muted-foreground">
        <span>{label}</span>
        {kit.current && (
          // The row's own number, as in the row viewer and the table, so a filter never changes it.
          <span>{formatMsg("artifacts.kit.progress.position", { n: kit.current.id + 1, total: kit.data.total })}</span>
        )}
      </div>
      <TaskProgress
        value={done}
        max={total}
        count={`${percent}%`}
        done={total > 0 && done === total}
        aria-label={label}
      />
      {/* The check draws when the last label lands, not on a dataset that opens complete. */}
      <AnimatePresence initial={false}>
        {total > 0 && done === total && (
          <p
            key="done"
            role="status"
            className="flex items-center gap-1.5 text-xs font-medium text-foreground"
          >
            <DrawnCheck className="size-3.5" />
            {msg("artifacts.kit.progress.all_done")}
          </p>
        )}
      </AnimatePresence>
    </div>
  );
}
