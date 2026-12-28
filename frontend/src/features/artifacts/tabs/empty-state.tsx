"use client";

/**
 * The loading rows, the load error and the empty state that the artifact pane's list tabs
 * (Tasks, Data, Artifacts) share, so the three tabs look and act the same (SKY-1154).
 */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { EmptyState as SharedEmptyState } from "@/shared/ui/empty-state";
import type { Icon } from "@/shared/ui/icons";
import { PANE_ROW_CLASS } from "@/shared/ui/list-row";
import { Button } from "@/shared/ui/primitives/button";
import { Skeleton } from "@/shared/ui/skeleton";

/**
 * Show an icon tile, one line and an optional action, centered in the tab as the Data tab shows its
 * empty list.
 *
 * Args:
 *   icon: The tab's icon.
 *   text: The line.
 *   description: A smaller line below it.
 *   action: The button label; required with onAction.
 *   onAction: The action; without it no button shows.
 */
export function EmptyState({
  icon,
  text,
  description,
  ...rest
}: { icon: Icon; text: string; description?: string } & (
  | { action: string; onAction: () => void }
  | { action?: string; onAction?: undefined }
)) {
  return (
    <div data-empty className="flex flex-1 items-center justify-center p-6">
      <SharedEmptyState
        icon={icon}
        iconWrap="tile"
        title={text}
        description={description}
        className="max-w-xs py-0 text-balance"
      >
        {rest.onAction && (
          <Button variant="outline" size="sm" onClick={rest.onAction}>
            {rest.action}
          </Button>
        )}
      </SharedEmptyState>
    </div>
  );
}

/**
 * Show the row bones a list tab shows before its first read ends.
 *
 * Args:
 *   rows: How many rows to draw, normally the count the list last showed.
 *   variant: `titles` for one-line rows (Artifacts), `tasks` for the Tasks tab's sort button and
 *     rows with a menu and a small second line, `runs` for the same with no second line
 *     (Optimizations), and `background` for the plain rows of the Background tasks tab.
 */
export function TabLoading({
  rows,
  variant,
}: {
  rows: number;
  variant: "titles" | "tasks" | "runs" | "background";
}) {
  const menu = variant === "tasks" || variant === "runs";
  const plain = variant === "background";
  return (
    <div role="status">
      <span data-loading className="sr-only">
        {msg("artifacts.loading")}
      </span>
      {rows > 0 && (
        <div aria-hidden="true" className="space-y-3 p-3">
          {menu && (
            <div className="flex h-7 items-center justify-end px-2">
              <Skeleton width={72} height={12} containerClassName="leading-none" />
            </div>
          )}
          <ul className={plain ? undefined : "space-y-2"}>
            {Array.from({ length: rows }, (_, row) => (
              <li key={row} className={plain ? "px-2 py-1.5" : cn("space-y-1.5", PANE_ROW_CLASS)}>
                <div className={cn("flex items-center gap-2 text-sm", menu && "h-7")}>
                  {(menu || plain) && (
                    <Skeleton width={14} height={14} containerClassName="shrink-0 leading-none" />
                  )}
                  <Skeleton width={row % 2 ? "42%" : "58%"} containerClassName="min-w-0 flex-1" />
                </div>
                {variant === "tasks" && (
                  <div className="text-xs">
                    <Skeleton width="34%" />
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/**
 * Show the line and the Retry button a list tab shows when its first read fails.
 *
 * Args:
 *   text: The line that says what did not load.
 *   onRetry: Reads again.
 */
export function TabLoadError({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div data-load-error className="flex flex-col items-start gap-2 p-4">
      <p role="alert" className="text-sm text-muted-foreground">
        {text}
      </p>
      <Button variant="outline" size="xs" onClick={onRetry}>
        {msg("artifacts.retry")}
      </Button>
    </div>
  );
}
