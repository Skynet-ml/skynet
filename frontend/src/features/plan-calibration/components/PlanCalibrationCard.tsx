"use client";

import { useRef, useState, type ReactNode } from "react";
import { ClaudeCode } from "@lobehub/icons";

import { cliLabel } from "@/features/local-runtime";
import {
  browserTimeZone,
  defaultRule,
  describeSchedule,
  ScheduleEditor,
  scheduleProblem,
} from "@/features/optimizations/schedule";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { ScheduleRule } from "@/shared/types/continuous";
import { getActiveDir, getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ChatText, Check, CheckCircle, CircleNotch, Clock, File, Info, PencilSimple, Warning, X } from "@/shared/ui/icons";
import { HarnessLogo } from "@/shared/ui/harness-logo";
import { InfoRows } from "@/shared/ui/info-rows";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import {
  cancelCalibration,
  openCliSession,
  setCalibrationSchedule,
  startCalibration,
  usePlanCalibration,
} from "../hooks/use-plan-calibration";
import {
  formatDate,
  formatDuration,
  formatRatePercent,
  formatWhen,
  lastMeasuredAt,
  MODEL_LIMIT_PREFIX,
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

// Both plans always show, so a CLI with no rate reads as not measured.
const PROVIDERS = ["claude", "codex"] as const;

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
          // The box hugs the icon, so the "i" sits next to its label with no
          // dead space on either side; the ::after keeps a 36px hit area.
          className="relative flex size-5 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors after:absolute after:-inset-2 after:content-[''] hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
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

/** The session details in the shared info-tooltip rows. */
function SessionDetails({ session }: { session: CliSessionSummary }) {
  const locale = getActiveIntlLocale();
  return (
    <InfoRows
      rows={[
        { icon: ChatText, label: msg("planCalibration.session.messages"), value: session.message_count.toLocaleString(locale) },
        { icon: Clock, label: msg("planCalibration.session.updated"), value: formatWhen(session.updated_at, locale) ?? "" },
        { icon: File, label: msg("planCalibration.session.file"), value: session.path, dir: "ltr", truncate: true },
      ]}
    />
  );
}

/**
 * A CLI process as a card with its CLI mark and title. A process with a chat
 * file also gets an "i" tooltip with its details and a button that opens the chat.
 */
function SessionCard({ stop, session }: { stop: CalibrationStop; session: CliSessionSummary | null }) {
  const [open, setOpen] = useState(false);
  const title = session?.title ?? cliName(stop.label);
  const inClaude = stop.label === "claude";
  // A Claude chat opens in the Claude app; the dialog stays for Codex and as the fallback.
  const openChat = (pid: number) => {
    if (!inClaude) return setOpen(true);
    void openCliSession(pid).then((ok) => ok || setOpen(true), () => setOpen(true));
  };
  return (
    <li className="flex shrink-0 items-center gap-3 rounded-md border border-border/60 p-3 text-sm">
      <CliMark label={stop.label} />
      <bdi className="min-w-0 flex-1 truncate font-medium">{title}</bdi>
      {session && stop.pid !== null && (
        <>
          <InfoTip label={msg("planCalibration.session.details")} className="w-80 px-2.5 py-2 leading-snug">
            <SessionDetails session={session} />
          </InfoTip>
          {/* An icon button shows its aria-label as a tooltip. */}
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={msg(inClaude ? "planCalibration.session.openInClaude" : "planCalibration.session.openChat")}
            onClick={() => openChat(stop.pid!)}
          >
            <ChatText aria-hidden="true" />
          </Button>
          <CliSessionChatDialog pid={stop.pid} cli={stop.label} title={title} open={open} onOpenChange={setOpen} />
        </>
      )}
    </li>
  );
}

/** One row for each plan: its mark and name, then its rates or a "not measured" line. */
function ProviderRates({ rates, locale }: { rates: readonly CalibrationRate[]; locale: string }) {
  return (
    <ul className="flex flex-col gap-2">
      {PROVIDERS.map((cli) => {
        const own = rates.filter((rate) => rate.cli === cli);
        return (
          <li key={cli} className="flex items-start gap-3 rounded-md border border-border/60 p-3 text-sm">
            <CliMark label={cli} />
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <p className="font-medium">{cliLabel(cli)}</p>
              {own.length === 0 ? (
                <p className="text-muted-foreground">{msg("planCalibration.provider.none")}</p>
              ) : (
                own.map((rate) => <p key={`${rate.limit}:${rate.model}`}>{rateText(rate, locale)}</p>)
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

/** What a start stops on this Mac: a card for each CLI process and a plain row for each Skynet run. */
function StopList({ stops }: { stops: readonly CalibrationStop[] }) {
  if (stops.length === 0) {
    return <p className="text-sm text-muted-foreground">{msg("planCalibration.wouldStop.none")}</p>;
  }
  return (
    // Three session cards (58px each, 6px gaps) show at once; the rest scroll.
    <ul className="-me-1 flex max-h-[186px] flex-col gap-1.5 overflow-y-auto overscroll-contain pe-1">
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
  onSchedule: (rule: ScheduleRule | null) => Promise<boolean>;
}) {
  const locale = getActiveIntlLocale();
  const [confirming, setConfirming] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<MessageKey | null>(null);
  // The rule being edited; null while the schedule only shows.
  const [editing, setEditing] = useState<ScheduleRule | null>(null);
  const running = state?.status === "running";
  const result = state ? RESULT_KEYS[state.status] : undefined;
  // A run that a restart stopped has no finish time, so the card shows when it started and no length.
  const lastTime = formatWhen(state?.finished_at ?? (running ? null : (state?.started_at ?? null)), locale);
  const startedTime = formatWhen(state?.started_at ?? null, locale);
  const nextTime = formatWhen(state?.next_run_at ?? null, locale);
  const measuredOn = formatDate(lastMeasuredAt(state?.rates ?? []), locale);
  // While running there is no finish time, so the poll's re-render moves the elapsed time on.
  const took = formatDuration(state?.started_at ?? null, running ? null : (state?.finished_at ?? null), locale);

  const act = async (run: () => Promise<boolean>, failure: MessageKey) => {
    setPending(true);
    setError(null);
    const ok = await run().catch(() => false);
    setPending(false);
    if (!ok) setError(failure);
    return ok;
  };

  const saveSchedule = async (rule: ScheduleRule | null) => {
    if (await act(() => onSchedule(rule), "planCalibration.schedule.failed")) setEditing(null);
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
        <InfoTip label={msg("planCalibration.about")} className="text-start">{msg("planCalibration.intro")}</InfoTip>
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
          {took && <p className="text-xs text-muted-foreground">{msg("planCalibration.elapsed", { duration: took })}</p>}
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
              <p className="text-xs text-muted-foreground">
                {msg("planCalibration.lastRun", { time: lastTime })}
                {took && state.finished_at && ` · ${msg("planCalibration.took", { duration: took })}`}
              </p>
            )
            : measuredOn && (
              <p className="text-xs text-muted-foreground">{msg("planCalibration.measuredOn", { date: measuredOn })}</p>
            )}
          <ProviderRates rates={state.rates} locale={locale} />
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
            {editing === null && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    className="ms-auto"
                    disabled={pending}
                    onClick={() => setEditing(state.schedule ?? defaultRule(browserTimeZone()))}
                    aria-label={msg("continuous_tab.schedule.edit")}
                  >
                    <PencilSimple className="size-4" aria-hidden />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{msg("continuous_tab.schedule.edit")}</TooltipContent>
              </Tooltip>
            )}
          </div>
          {editing === null ? (
            <>
              <p className="text-sm text-muted-foreground">
                {state.schedule ? describeSchedule(state.schedule) : msg("planCalibration.schedule.off")}
              </p>
              {state.schedule && nextTime && (
                <p className="text-xs text-muted-foreground">{msg("planCalibration.schedule.next", { time: nextTime })}</p>
              )}
            </>
          ) : (
            <div className="space-y-4 animate-in fade-in-0 duration-200 motion-reduce:animate-none">
              <ScheduleEditor value={editing} onChange={setEditing} idPrefix="calibration-schedule" noHourly />
              <div className="flex w-full max-w-xl flex-col gap-2">
                <div className="grid grid-cols-2 gap-2">
                  <Button
                    variant="outline"
                    size="icon-sm"
                    className="w-full"
                    aria-label={msg("continuous_tab.schedule.cancel")}
                    disabled={pending}
                    onClick={() => setEditing(null)}
                  >
                    <X className="size-4" aria-hidden />
                  </Button>
                  <Button
                    size="icon-sm"
                    className="w-full"
                    aria-label={msg("continuous_tab.schedule.save")}
                    disabled={pending || scheduleProblem(editing) != null}
                    onClick={() => void saveSchedule(editing)}
                  >
                    <Check className="size-4" aria-hidden />
                  </Button>
                </div>
                {state.schedule && (
                  <Button variant="ghost" size="sm" disabled={pending} onClick={() => void saveSchedule(null)}>
                    {msg("planCalibration.schedule.turnOff")}
                  </Button>
                )}
              </div>
            </div>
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
      onSchedule={(rule) => then(setCalibrationSchedule(rule))}
    />
  );
}
