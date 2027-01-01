"use client";

import { useEffect, useRef, useSyncExternalStore, type ReactNode, type RefObject } from "react";

import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { DrawnCheck, IconSwap } from "@/shared/ui/icon-swap";
import { DownloadSimple, Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { Spinner } from "@/shared/ui/spinner";
import { waitText } from "@/shared/ui/wait-progress";
import { formatPercent } from "../lib/cli-usage";
import {
  formatMegabytes,
  updateFraction,
  updateId,
  type CliUpdate,
  type CliUpdateProgress,
} from "../lib/cli-update";
import {
  clearUpdateResult,
  readUpdates,
  runUpdate,
  subscribeUpdates,
  updateStartedAt,
} from "../lib/update-store";

// The check mark stays, then fades out in the last 300 ms.
const DONE_MS = 2_000;

/** A ring that fills as the download arrives. */
function ProgressRing({ fraction }: { fraction: number }) {
  const radius = 6;
  const length = 2 * Math.PI * radius;
  return (
    <svg
      viewBox="0 0 16 16"
      className="size-4 -rotate-90"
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
        strokeDashoffset={length * (1 - fraction)}
        className="text-primary transition-[stroke-dashoffset] duration-500 ease-out motion-reduce:transition-none"
      />
    </svg>
  );
}

/** Skynet can update this CLI now, so its button shows. */
export const canUpdate = (update: CliUpdate | undefined) => update?.status === "available" && update.automatic;

/** The update button of one CLI. It shows the progress of the update, then a check mark that fades out. */
export function CliUpdateButton({
  name,
  update,
  progress,
  wait,
  onUpdate,
  buttonRef,
}: {
  name: string;
  update: CliUpdate | undefined;
  progress: CliUpdateProgress | undefined;
  /** The time of an update that takes long. */
  wait?: Wait | null;
  onUpdate: () => void;
  buttonRef?: RefObject<HTMLButtonElement | null>;
}) {
  const running = progress?.status === "running";
  const done = progress?.status === "updated";
  if (!running && !done && !canUpdate(update)) return null;
  const locale = getActiveIntlLocale();
  const fraction = progress ? updateFraction(progress) : null;
  let label = msg("localUsage.update", { cli: name, version: update?.latest ?? "" });
  if (done) label = msg("localUsage.updated", { cli: name, version: progress.version ?? "" });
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
  const percent = fraction === null ? null : formatPercent(fraction * 100, locale);
  const time = running && wait ? waitText(wait).time : null;
  const button = (
    <Tooltip>
      <TooltipTrigger asChild>
        {/* Not `disabled` while it runs: a disabled button gets no hover, so the progress would not show. */}
        <Button
          ref={buttonRef}
          size="icon-sm"
          variant="ghost"
          aria-label={label}
          aria-disabled={running || done || undefined}
          className={cn(
            "text-muted-foreground hover:text-foreground",
            (running || done) && "cursor-default",
            done &&
              "animate-out fade-out fill-mode-forwards duration-300 [--tw-animation-delay:1700ms] motion-reduce:animate-none",
          )}
          onClick={running || done ? undefined : onUpdate}
        >
          <IconSwap id={running ? "running" : done ? "done" : "update"}>
            {running ? (
              fraction === null ? (
                <Spinner now size="sm" className="text-primary" />
              ) : (
                <ProgressRing fraction={fraction} />
              )
            ) : done ? (
              <DrawnCheck className="size-4 text-[var(--status-success)]" />
            ) : (
              <DownloadSimple className="size-4 group-hover/btn:scale-110" aria-hidden="true" />
            )}
          </IconSwap>
        </Button>
      </TooltipTrigger>
      <TooltipContent side="top" dir={getActiveDir()} className="max-w-none whitespace-nowrap">
        {label}
      </TooltipContent>
    </Tooltip>
  );
  return (
    <>
      {/* In the button's row, so the settings under it do not move. */}
      {running && (percent || time) && (
        <span
          role="progressbar"
          aria-label={msg("localUsage.updating", { cli: name })}
          aria-valuenow={fraction === null ? undefined : Math.round(fraction * 100)}
          aria-valuetext={[percent, time].filter(Boolean).join(", ")}
          className="flex gap-2 text-xs tabular-nums text-muted-foreground"
        >
          {percent && <span>{percent}</span>}
          {time && <span>{time}</span>}
        </span>
      )}
      {button}
    </>
  );
}

// What the backend knows about the installed version; a "broken" one gets no turn.
type Compatibility = { status: "broken" | "unsupported" | "limited"; recommended: string };
const COMPATIBILITY_KEYS = {
  broken: "localUsage.versionBroken",
  unsupported: "localUsage.versionUnsupported",
  limited: "localUsage.versionLimited",
} as const;

/** What the button cannot say: a version that does not work well, a failed update or check, or the command to run by hand. A success is only for screen readers. */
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
  const compatibility = (update as { compatibility?: Compatibility | null } | undefined)?.compatibility;
  switch (progress?.status) {
    case "running":
      break;
    case "updated":
      text = msg("localUsage.updated", { cli: name, version: progress.version ?? "" });
      break;
    case "busy":
      text = msg("localUsage.updateBusy", { cli: name });
      break;
    case "unchanged":
    case "timeout":
    case "error":
      icon = <Warning className="mt-0.5 size-3.5 shrink-0 text-[var(--status-failed)]" aria-hidden="true" />;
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
      if (compatibility) {
        icon = <Warning className="mt-0.5 size-3.5 shrink-0 text-[var(--warning)]" aria-hidden="true" />;
        text = msg(COMPATIBILITY_KEYS[compatibility.status], {
          cli: name,
          version: update?.current ?? "",
          recommended: compatibility.recommended,
        });
      }
  }
  return (
    // The empty region stays in the page: a screen reader reads only a change in a region it knows.
    <div
      role="status"
      className={
        text && progress?.status !== "updated"
          ? "flex items-start gap-1.5 text-xs text-muted-foreground"
          : "sr-only"
      }
    >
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

/**
 * The update button and note of one CLI. Both are empty for a CLI that is not on this Mac.
 * `row` holds the CLI dropdown, which takes the focus of a button that goes away.
 */
export function useCliUpdate(
  tab: string,
  name: string,
  row: RefObject<HTMLElement | null>,
): { button: ReactNode; note: ReactNode } {
  const id = updateId(tab);
  const state = useSyncExternalStore(subscribeUpdates, readUpdates, readUpdates);
  const buttonRef = useRef<HTMLButtonElement>(null);
  // A success goes after DONE_MS; another result shows until the user leaves the CLI.
  // A result that comes after the user left waits for the next visit.
  useEffect(() => () => clearUpdateResult(id), [id]);
  const update = state.updates.find((item) => item.id === id);
  const progress = state.progress[id];
  const done = progress?.status === "updated";
  const running = progress?.status === "running";
  const startedAt = updateStartedAt(id);
  const wait = useWait({
    key: `cli-update:${id}`,
    active: running,
    startedAt,
    failed: !done || startedAt === null,
    // Without the start, the bytes give no rate.
    measured:
      startedAt !== null && progress && progress.bytes !== null && progress.total
        ? { done: progress.bytes, total: progress.total }
        : null,
  });
  useEffect(() => {
    if (!done) return;
    const timer = setTimeout(() => {
      // The focus of a removed button falls back to the top of the page. The button stays when an
      // even newer version is available.
      const stays = canUpdate(readUpdates().updates.find((item) => item.id === id));
      if (!stays && buttonRef.current && document.activeElement === buttonRef.current) {
        row.current?.querySelector<HTMLElement>('[role="combobox"]')?.focus();
      }
      clearUpdateResult(id);
    }, DONE_MS);
    return () => clearTimeout(timer);
  }, [id, done, row]);
  if (!update && !progress) return { button: null, note: null };
  return {
    button: (
      <CliUpdateButton
        name={name}
        update={update}
        progress={progress}
        wait={wait}
        onUpdate={() => void runUpdate(id)}
        buttonRef={buttonRef}
      />
    ),
    note: <CliUpdateNote name={name} update={update} progress={progress} />,
  };
}
