"use client";

/**
 * The loading rows, the load error and the empty state that the artifact pane's list tabs
 * (Tasks, Data, Artifacts) share, so the three tabs look and act the same (SKY-1154).
 */

import * as React from "react";

import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { EmptyState as SharedEmptyState } from "@/shared/ui/empty-state";
import type { Icon } from "@/shared/ui/icons";
import { PANE_ROW_CLASS } from "@/shared/ui/list-row";
import { LoadingState } from "@/shared/ui/loading-state";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { Bone, Ghost, Skeleton, TextBone } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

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
 * Show the bones of `EmptyState`, for a list that was empty the last time.
 *
 * Args:
 *   text: The line of the empty state.
 */
export function EmptyBones({ text }: { text: string }) {
  return (
    <div aria-hidden="true" className="flex flex-1 items-center justify-center p-6">
      <div className="flex max-w-xs flex-col items-center gap-3 text-center text-balance">
        <Bone className="size-12 rounded-soft" />
        <p className="text-base font-medium">
          <TextBone>{text}</TextBone>
        </p>
      </div>
    </div>
  );
}

/**
 * Follow a list tab's first read.
 *
 * Args:
 *   key: What the tab reads.
 *   active: True until the first read ends.
 *   failed: The last read failed.
 *   subject: The chat whose list it is, when one mounted tab shows several chats.
 *
 * Returns:
 *   The wait for `TabLoading`.
 */
export function useTabWait(
  key: string,
  active: boolean,
  failed: boolean,
  subject?: string | null,
): Wait | null {
  // The pane reads the lists before the tab opens, so a tab that opens during the read
  // does not know when it began.
  const [joined] = React.useState(active);
  return useWait({ key, active, subject, failed: joined || failed, typicalMs: 2000 });
}

type LoadingVariant = "titles" | "tasks" | "runs" | "background";

/** The bones of one row, with the parts and sizes of the tab's real row. */
function RowBones({ variant, short }: { variant: LoadingVariant; short: boolean }) {
  const name = <Skeleton width={short ? "42%" : "58%"} containerClassName="min-w-0 flex-1" />;
  if (variant === "titles")
    return (
      <div className="flex items-baseline gap-2 text-sm">
        {name}
        <Skeleton width={48} containerClassName="shrink-0 text-xs" />
      </div>
    );
  if (variant === "background")
    return (
      <div className="flex items-center gap-2 text-sm">
        <Bone className="size-2.5 rounded-none" />
        <Bone className="size-3.5 rounded-sm" />
        {name}
        <Skeleton width={56} containerClassName="shrink-0 text-xs" />
      </div>
    );
  return (
    <>
      <div className="flex items-center gap-2 text-sm">
        <Bone className={variant === "runs" ? "size-2 rounded-none" : "size-4 rounded-none"} />
        {name}
        <Ghost>
          <Badge variant="secondary" size="sm">
            {msg(
              variant === "runs"
                ? "artifacts.jobs_tab.chip.optimization"
                : "artifacts.jobs_tab.chip.job",
            )}
          </Badge>
        </Ghost>
        {variant === "runs" ? (
          <Skeleton width={56} containerClassName="shrink-0 text-xs" />
        ) : (
          <Ghost>
            <Badge variant="meta" size="sm">
              {msg("artifacts.jobs_tab.chip.agent")}
            </Badge>
          </Ghost>
        )}
        <span className="flex size-7 shrink-0 items-center justify-center any-pointer-coarse:size-[44px]">
          <Bone className="size-3.5 rounded-sm" />
        </span>
      </div>
      {variant === "tasks" && (
        <div className="flex gap-3 text-xs">
          <Skeleton width="34%" containerClassName="min-w-0 flex-1" />
          <Skeleton width={32} containerClassName="shrink-0" />
        </div>
      )}
    </>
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
 *   empty: The line of the tab's empty state, whose bones show when `rows` is 0.
 *   wait: The read's progress, from `useTabWait`.
 */
export function TabLoading({
  rows,
  variant,
  empty,
  wait,
}: {
  rows: number;
  variant: LoadingVariant;
  empty: string;
  wait: Wait | null;
}) {
  const plain = variant === "background";
  return (
    <div className="relative flex min-h-24 flex-1 flex-col">
      <div role="status" className="flex flex-1 flex-col">
        <span data-loading className="sr-only">
          {msg("artifacts.loading")}
        </span>
        {rows === 0 ? (
          <EmptyBones text={empty} />
        ) : (
          <div aria-hidden="true" className="space-y-3 p-3">
            {(variant === "tasks" || variant === "runs") && (
              <div className="flex h-7 items-center justify-end gap-1 px-2 any-pointer-coarse:h-[44px]">
                <Bone className="size-3 rounded-sm" />
                <Skeleton width={56} height={12} containerClassName="leading-none" />
              </div>
            )}
            <ul className={plain ? undefined : "space-y-2"}>
              {Array.from({ length: rows }, (_, row) => (
                <li
                  key={row}
                  className={
                    plain
                      ? "px-2 py-1.5"
                      : cn(
                          variant === "tasks" && "space-y-1.5",
                          // A title row is one button, with room at its end for the hidden actions.
                          variant === "titles" &&
                            "flex flex-col justify-center pe-36 any-pointer-coarse:min-h-[44px] any-pointer-coarse:pe-[calc(4*44px+1.25rem)]",
                          PANE_ROW_CLASS,
                        )
                  }
                >
                  <RowBones variant={variant} short={row % 2 === 1} />
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
      <WaitProgress floating wait={wait} label={msg("artifacts.loading")} />
    </div>
  );
}

/** Follow the load of a tab's code. Its boundary unmounts at the end, so it uses a fixed estimate. */
export function useCodeWait(): Wait | null {
  return useWait({ key: "artifact-tab-code", active: true, typicalMs: 2000 });
}

/** Show the load of a tab's code: plain bones, because the tab's own skeleton comes with the code. */
export function CodeLoading({ className }: { className?: string }) {
  const wait = useCodeWait();
  return (
    <div className={cn("flex flex-col items-center justify-center gap-4 px-4 py-10", className)}>
      <LoadingState wait={wait} srLabel={msg("artifacts.loading")} className="py-0" />
      <WaitProgress wait={wait} label={msg("artifacts.loading")} />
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
