"use client";

import { Fragment, useRef, useState, type ReactNode } from "react";
import { ClaudeCode } from "@lobehub/icons";

import { cliLabel } from "@/features/local-runtime";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChatText, CheckCircle, CircleNotch, Clock, File, Info, Warning } from "@/shared/ui/icons";
import { HarnessLogo } from "@/shared/ui/harness-logo";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { Segmented } from "@/shared/ui/segmented";
import {
  cancelCalibration,
  setCalibrationSchedule,
  startCalibration,
  usePlanCalibration,
} from "../hooks/use-plan-calibration";
import {
  formatDate,
  formatRatePercent,
  formatWhen,
  lastMeasuredAt,
  MODEL_LIMIT_PREFIX,
  SCHEDULE_DAYS,
  SCHEDULE_KEYS,
  scheduleDays,
  scheduleValue,
  type CalibrationRate,
  type CalibrationState,
  type CalibrationStatus,
  type CalibrationStop,
  type CliSessionSummary,
} from "../lib/calibration";
import { CliSessionChatDialog, cliName } from "./CliSessionChat";

const RESULT_KEYS: Partial<Record<CalibrationStatus, MessageKey>> = {
  done: "planCalibration.status.done",
  inconclusive: "planCalibration.status.inconclusive",
  failed: "planCalibration.status.failed",
};

/** One measured rate in plain words. */
function rateText(rate: CalibrationRate, locale: string): string {
  const params = {
    cli: cliLabel(rate.cli),
    model: rate.model,
    percent: formatRatePercent(rate.percent_per_million_tokens, locale),
  };
  return rate.limit.startsWith(MODEL_LIMIT_PREFIX)
    ? msg("planCalibration.rate.model", { ...params, limit: rate.limit.slice(MODEL_LIMIT_PREFIX.length) })
    : msg("planCalibration.rate.weekly", params);
}

// Select and segment rules resize every bare <svg>; an inline size opts the brand glyph out.
const LOGO_SIZE = 20;
const GLYPH = { className: "text-inherit", style: { width: LOGO_SIZE, height: LOGO_SIZE } };

/** The brand mark of a stopped CLI, named for screen readers; an unknown CLI keeps its name as text. */
function CliMark({ label }: { label: string }) {
  const name = cliName(label);
  if (label !== "claude" && label !== "codex") {
    return <span className="shrink-0 text-xs font-medium text-muted-foreground">{name}</span>;
  }
  return (
    <span role="img" aria-label={name} title={name} dir="ltr" className="inline-flex shrink-0">
      {label === "claude" ? (
        <ClaudeCode.Avatar size={LOGO_SIZE} iconClassName={GLYPH.className} iconStyle={GLYPH.style} />
      ) : (
        <HarnessLogo harness="codex" size={LOGO_SIZE} />
      )}
    </span>
  );
}

/**
 * An "i" button that shows its content in a tooltip, styled like the model
 * details tooltip. It opens on hover, keyboard focus or tap (Radix tooltips
 * ignore taps, so a click toggles it too).
 */
function InfoTip({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  // A mouse click must not close the tooltip its hover just opened.
  const pointerType = useRef("");
  // Radix closes an open tooltip on pointerdown, before the click, so the tap reads the state from before.
  const wasOpen = useRef(false);
  return (
    <Tooltip open={open} onOpenChange={setOpen}>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={label}
          onPointerDown={(e) => {
            pointerType.current = e.pointerType;
            wasOpen.current = open;
          }}
          onClick={(e) => {
            e.preventDefault();
            if (pointerType.current === "touch") setOpen(!wasOpen.current);
            else setOpen(true);
          }}
          className="flex min-h-[44px] w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring lg:min-h-0 lg:size-6"
        >
          <Info className="size-3.5" aria-hidden="true" />
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" className={cn("max-w-72 leading-relaxed", className)} dir={getActiveDir()}>
        {children}
      </TooltipContent>
    </Tooltip>
  );
}

/** The session details as icon, term and value rows, like the model details tooltip. */
function SessionDetails({ title, session }: { title: string; session: CliSessionSummary }) {
  const locale = getActiveIntlLocale();
  const rows = [
    [ChatText, msg("planCalibration.session.messages"), session.message_count.toLocaleString(locale)],
    [Clock, msg("planCalibration.session.updated"), formatWhen(session.updated_at, locale) ?? ""],
    [File, msg("planCalibration.session.file"), session.path],
  ] as const;
  return (
    <>
      <bdi className="mb-1 block text-center font-medium">{title}</bdi>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
        {rows.map(([Icon, term, value]) => (
          <Fragment key={term}>
            <dt className="flex items-center gap-1.5 opacity-70">
              <Icon className="size-3 shrink-0" aria-hidden="true" />
              {term}
            </dt>
            <dd className="min-w-0 break-all tabular-nums">
              <bdi dir={Icon === File ? "ltr" : undefined}>{value}</bdi>
            </dd>
          </Fragment>
        ))}
      </dl>
    </>
  );
}

/**
 * A CLI process as a card with its CLI mark and title. A process with a chat
 * file also gets an "i" tooltip with its details and a button that opens the chat.
 */
function SessionCard({ stop, session }: { stop: CalibrationStop; session: CliSessionSummary | null }) {
  const [open, setOpen] = useState(false);
  const title = session?.title ?? cliName(stop.label);
  return (
    <li className="flex items-center gap-3 rounded-md border border-border/60 p-3 text-sm">
      <CliMark label={stop.label} />
      <bdi className="min-w-0 flex-1 truncate font-medium">{title}</bdi>
      {session && stop.pid !== null && (
        <>
          <InfoTip label={msg("planCalibration.session.details")} className="max-w-80 px-2.5 py-2 leading-snug">
            <SessionDetails title={title} session={session} />
          </InfoTip>
          {/* An icon button shows its aria-label as a tooltip. */}
          <Button size="icon-sm" variant="ghost" aria-label={msg("planCalibration.session.openChat")} onClick={() => setOpen(true)}>
            <ChatText aria-hidden="true" />
          </Button>
          <CliSessionChatDialog pid={stop.pid} cli={stop.label} title={title} open={open} onOpenChange={setOpen} />
        </>
      )}
    </li>
  );
}

/** What a start stops on this Mac: a card for each CLI process and a plain row for each Skynet run. */
function StopList({ stops }: { stops: readonly CalibrationStop[] }) {
  if (stops.length === 0) {
    return <p className="text-sm text-muted-foreground">{msg("planCalibration.wouldStop.none")}</p>;
  }
  return (
    <ul className="flex flex-col gap-1.5">
      {stops.map((stop) => {
        const key = `${stop.kind}:${stop.pid ?? stop.label}`;
        if (stop.kind === "cli_process") {
          return <SessionCard key={key} stop={stop} session={stop.session ?? null} />;
        }
        return (
          <li key={key} className="flex items-baseline gap-2 text-sm">
            <span className="shrink-0 text-muted-foreground">{msg("planCalibration.kind.run")}</span>
            <bdi className="min-w-0 truncate font-medium">{stop.label}</bdi>
          </li>
        );
      })}
    </ul>
  );
}

/** The card body for a loaded or failed state; split out so tests render it without fetching. */
export function PlanCalibrationView({
  state,
  failed,
  onRefresh,
  onStart,
  onCancel,
  onSchedule,
}: {
  state: CalibrationState | null;
  failed: boolean;
  /** Reads the state again; null when the read fails. */
  onRefresh: () => Promise<CalibrationState | null>;
  onStart: () => Promise<"started" | "busy" | "error">;
  onCancel: () => Promise<boolean>;
  onSchedule: (intervalDays: number | null) => Promise<boolean>;
}) {
  const locale = getActiveIntlLocale();
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<MessageKey | null>(null);
  const running = state?.status === "running";
  const result = state ? RESULT_KEYS[state.status] : undefined;
  const lastTime = formatWhen(state?.finished_at ?? null, locale);
  const startedTime = formatWhen(state?.started_at ?? null, locale);
  const nextTime = formatWhen(state?.next_run_at ?? null, locale);
  const measuredOn = formatDate(lastMeasuredAt(state?.rates ?? []), locale);

  const act = async (run: () => Promise<boolean>, failure: MessageKey) => {
    setPending(true);
    setError(null);
    const ok = await run().catch(() => false);
    setPending(false);
    if (!ok) setError(failure);
  };

  const start = () =>
    act(async () => {
      const outcome = await onStart();
      setConfirming(false);
      // Another start won the race: the poll shows that one running.
      return outcome !== "error";
    }, "planCalibration.startFailed");

  // The card does not poll while idle, and a start stops every listed
  // session, so the confirm shows a list read on this press. A calibration
  // that started since the last read (a scheduled one) gets no confirm.
  const review = () =>
    act(async () => {
      const fresh = await onRefresh();
      if (fresh && fresh.status !== "running") setConfirming(true);
      return fresh !== null;
    }, "planCalibration.loadFailed");

  return (
    <section data-setup="plan-calibration" className="flex flex-col gap-4 rounded-lg border border-border p-4">
      <div className="flex items-center gap-1.5">
        <p className="text-base font-medium text-foreground">{msg("planCalibration.title")}</p>
        <InfoTip label={msg("planCalibration.about")}>{msg("planCalibration.intro")}</InfoTip>
      </div>

      {failed && !state && <InlineErrorRow message={msg("planCalibration.loadFailed")} />}

      {running && (
        <div className="flex flex-col gap-3">
          <p aria-live="polite" className="flex items-center gap-1.5 text-sm font-medium">
            <CircleNotch className="size-4 shrink-0 animate-spin" aria-hidden="true" />
            <span className="agent-shimmer-text">{msg("planCalibration.running")}</span>
          </p>
          {startedTime && (
            <p className="text-xs text-muted-foreground">{msg("planCalibration.startedAt", { time: startedTime })}</p>
          )}
          <InlineWarningRow message={msg("planCalibration.blocked")} />
          <div>
            <Button
              size="sm"
              variant="outline"
              disabled={pending}
              onClick={() => void act(onCancel, "planCalibration.cancelFailed")}
            >
              {msg("planCalibration.cancel")}
            </Button>
          </div>
        </div>
      )}

      {/* A cancel leaves the status idle but keeps the last run's rates. */}
      {state && !running && (result || state.rates.length > 0) && (
        <div className="flex flex-col gap-2">
          {result && (
            <p
              className={cn(
                "flex items-start gap-1.5 text-sm",
                state.status === "done" ? "text-[var(--success)]" : "text-[var(--warning)]",
              )}
            >
              {state.status === "done" ? (
                <CheckCircle className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
              ) : (
                <Warning className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
              )}
              {msg(result)}
            </p>
          )}
          {result
            ? lastTime && (
              <p className="text-xs text-muted-foreground">{msg("planCalibration.lastRun", { time: lastTime })}</p>
            )
            : measuredOn && (
              <p className="text-xs text-muted-foreground">{msg("planCalibration.measuredOn", { date: measuredOn })}</p>
            )}
          {state.rates.length > 0 && (
            <ul className="flex flex-col gap-1">
              {state.rates.map((rate) => (
                <li key={`${rate.cli}:${rate.limit}:${rate.model}`} className="text-sm">
                  {rateText(rate, locale)}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {state && !running && (
        <div className="flex flex-col gap-3 border-t border-border/60 pt-4">
          <StopList stops={state.would_stop} />
          <Button className="w-full" disabled={pending} onClick={() => void review()}>
            {msg("planCalibration.start")}
          </Button>
        </div>
      )}

      {state && (
        <div className="flex flex-col gap-2 border-t border-border/60 pt-4">
          <div className="flex items-center gap-1.5">
            <p className="text-sm font-medium">
              {msg("planCalibration.schedule.label")}
            </p>
            <InfoTip label={msg("planCalibration.schedule.about")} className="max-w-64 text-center">
              {msg("planCalibration.schedule.note")}
            </InfoTip>
          </div>
          <Segmented
            value={scheduleValue(state.interval_days)}
            onChange={(value) =>
              void act(() => onSchedule(scheduleDays(value)), "planCalibration.schedule.failed")
            }
            options={SCHEDULE_DAYS.map((days) => {
              const value = scheduleValue(days)!;
              return { value, label: msg(SCHEDULE_KEYS[value]!), disabled: pending };
            })}
            label={msg("planCalibration.schedule.label")}
            size="sm"
          />
          {state.interval_days !== null && nextTime && (
            <p className="text-xs text-muted-foreground">{msg("planCalibration.schedule.next", { time: nextTime })}</p>
          )}
        </div>
      )}

      {error && (
        <p aria-live="polite" className="flex items-center gap-1.5 text-sm text-[var(--warning)]">
          <Warning className="size-4 shrink-0" aria-hidden="true" />
          {msg(error)}
        </p>
      )}

      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={msg("planCalibration.confirmTitle")}
        description={msg("planCalibration.warning")}
        confirmLabel={msg("planCalibration.confirm")}
        cancelLabel={msg("planCalibration.keep")}
        onConfirm={() => void start()}
        variant="danger"
        pending={pending}
      >
        {state && <StopList stops={state.would_stop} />}
      </ConfirmDialog>
    </section>
  );
}

/**
 * The pre-run plan calibration: it stops everything on this Mac that uses
 * the CLI plans and measures how much plan one token costs. Renders nothing
 * outside local mode.
 */
export function PlanCalibrationCard() {
  const { state, failed, reload } = usePlanCalibration();
  if (!isLocalMode()) return null;
  // Each action reads the state again, so the card shows what the backend did.
  async function then<T>(outcome: Promise<T>): Promise<T> {
    const value = await outcome;
    void reload();
    return value;
  }
  return (
    <PlanCalibrationView
      state={state}
      failed={failed}
      onRefresh={reload}
      onStart={() => then(startCalibration())}
      onCancel={() => then(cancelCalibration())}
      onSchedule={(days) => then(setCalibrationSchedule(days))}
    />
  );
}
