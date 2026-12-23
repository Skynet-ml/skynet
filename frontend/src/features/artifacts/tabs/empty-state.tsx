"use client";

/**
 * The loading line, the load error and the empty state that the artifact pane's list tabs
 * (Tasks, Data, Artifacts) share, so the three tabs look and act the same (SKY-1154).
 */

import * as React from "react";

import { msg } from "@/shared/lib/messages";
import { EmptyState as SharedEmptyState } from "@/shared/ui/empty-state";
import type { Icon } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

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

/** Show the line a list tab shows before its first read ends. */
export function TabLoading() {
  return (
    <p data-loading role="status" className="p-4 text-sm text-muted-foreground">
      {msg("artifacts.loading")}
    </p>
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
