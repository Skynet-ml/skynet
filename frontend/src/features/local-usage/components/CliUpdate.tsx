"use client";

import { useEffect, useSyncExternalStore, type ReactNode } from "react";

import { msg } from "@/shared/lib/messages";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { Check, DownloadSimple, Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { formatPercent } from "../lib/cli-usage";
import {
  formatMegabytes,
  updateFraction,
  updateId,
  type CliUpdate,
  type CliUpdateProgress,
} from "../lib/cli-update";
import { clearUpdateResult, readUpdates, runUpdate, subscribeUpdates } from "../lib/update-store";

/** A ring that fills as the download arrives; with no known size it spins as a short arc. */
function ProgressRing({ fraction }: { fraction: number | null }) {
  const radius = 6;
  const length = 2 * Math.PI * radius;
  return (
    <svg
      viewBox="0 0 16 16"
      className={cn("size-4 -rotate-90", fraction === null && "motion-safe:animate-spin")}
      aria-hidden="true"
    >
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        className="opacity-20"
      />
      <circle
        cx="8"
        cy="8"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={length}
        strokeDashoffset={length * (1 - (fraction ?? 0.25))}
        className="text-primary transition-[stroke-dashoffset] duration-500 ease-out motion-reduce:transition-none"
      />
    </svg>
  );
}

/** The update button of one CLI. While the update runs, it shows the progress. */
export function CliUpdateButton({
  name,
  update,
  progress,
  onUpdate,
}: {
  name: string;
  update: CliUpdate | undefined;
  progress: CliUpdateProgress | undefined;
  onUpdate: () => void;
}) {
  const running = progress?.status === "running";
  if (!running && !(update?.status === "available" && update.automatic)) return null;
  const locale = getActiveIntlLocale();
  const fraction = progress ? updateFraction(progress) : null;
  let label = msg("localUsage.update", { cli: name, version: update?.latest ?? "" });
  if (running) {
    label =
      fraction === null || progress.bytes === null || progress.total === null
        ? msg("localUsage.updating", { cli: name })
        : msg("localUsage.updateProgress", {
            cli: name,
            done: formatMegabytes(Math.min(progress.bytes, progress.total), locale),
            total: formatMegabytes(progress.total, locale),
            percent: formatPercent(fraction * 100, locale),
          });
  }
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        {/* Not `disabled` while it runs: a disabled button gets no hover, so the progress would not show. */}
        <Button
          size="icon-sm"
          variant="outline"
          aria-label={label}
          aria-disabled={running || undefined}
          className={cn(running && "cursor-default")}
          onClick={running ? undefined : onUpdate}
        >
          {running ? (
            <ProgressRing fraction={fraction} />
          ) : (
            <DownloadSimple className="size-4" aria-hidden="true" />
          )}
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top" dir={getActiveDir()} className="max-w-none whitespace-nowrap">
        {label}
      </TooltipContent>
    </Tooltip>
  );
}

/** What the button cannot say: how the update ended, a failed check, or the command to run by hand. */
export function CliUpdateNote({
  name,
  update,
  progress,
}: {
  name: string;
  update: CliUpdate | undefined;
  progress: CliUpdateProgress | undefined;
}) {
  let icon: ReactNode = null;
  let text: string | null = null;
  // Program output and commands are left-to-right, also in a right-to-left language.
  let code: string | null = null;
  switch (progress?.status) {
    case "running":
      break;
    case "updated":
      icon = <Check className="mt-0.5 size-3.5 shrink-0 text-[var(--success)]" aria-hidden="true" />;
      text = msg("localUsage.updated", { cli: name, version: progress.version ?? "" });
      break;
    case "busy":
      text = msg("localUsage.updateBusy", { cli: name });
      break;
    case "unchanged":
    case "timeout":
    case "error":
      icon = <Warning className="mt-0.5 size-3.5 shrink-0 text-[var(--warning)]" aria-hidden="true" />;
      code = progress.reason;
      text =
        progress.status === "unchanged"
          ? msg("localUsage.updateUnchanged", { cli: name, version: progress.version ?? "" })
          : msg(
              progress.status === "timeout" ? "localUsage.updateTimeout" : "localUsage.updateFailed",
              { cli: name },
            );
      break;
    default:
      if (update?.status === "unknown") text = msg("localUsage.updateUnknown", { cli: name });
      if (update?.status === "available" && !update.automatic) {
        code = update.manual;
        text = msg(code ? "localUsage.updateManual" : "localUsage.updateOther", {
          cli: name,
          version: update.latest ?? "",
        });
      }
  }
  return (
    <div role="status" className="flex items-start gap-1.5 text-xs text-muted-foreground empty:hidden">
      {icon}
      {text && (
        <div className="flex min-w-0 flex-col items-start gap-1">
          <p>{text}</p>
          {code && (
            <code dir="ltr" className="select-text break-words font-mono [overflow-wrap:anywhere]">
              {code}
            </code>
          )}
        </div>
      )}
    </div>
  );
}

/** The update button and note of one Usage tab. Both are empty for a CLI that is not on this Mac. */
export function useCliUpdate(tab: string, name: string): { button: ReactNode; note: ReactNode } {
  const id = updateId(tab);
  const state = useSyncExternalStore(subscribeUpdates, readUpdates, readUpdates);
  // A result shows until the user leaves the tab. A result that comes after that waits for the next visit.
  useEffect(() => () => clearUpdateResult(id), [id]);
  const update = state.updates.find((item) => item.id === id);
  const progress = state.progress[id];
  if (!update && !progress) return { button: null, note: null };
  return {
    button: (
      <CliUpdateButton
        name={name}
        update={update}
        progress={progress}
        onUpdate={() => void runUpdate(id)}
      />
    ),
    note: <CliUpdateNote name={name} update={update} progress={progress} />,
  };
}
