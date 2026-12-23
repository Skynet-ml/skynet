"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { formatCentsUsd } from "@/features/billing";
import { browserTimeZone, scheduleSummary } from "@/features/optimizations/schedule";
import type { ApiSource } from "@/shared/lib/api-route";
import { CHAT_MODE_LABEL, knownChatMode } from "@/shared/lib/chat-mode";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { AppDatePicker, toISODate } from "@/shared/ui/app-date-picker";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Clock, Pause, PencilSimple, Play, Repeat, Square, Trash } from "@/shared/ui/icons";
import { NumberInput } from "@/shared/ui/number-input";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";

import {
  endOfDay,
  intervalParts,
  scheduleReason,
  type ChatSchedule,
  type ScheduleReason,
} from "../lib/chat-schedules";
import {
  actOnSchedule,
  changeScheduleLimits,
  deleteSchedule,
  type ScheduleAction,
} from "../lib/chat-schedules-api";

const INTERVAL_KEYS = {
  minutes: "chat_schedule.every_minutes",
  hours: "chat_schedule.every_hours",
  days: "chat_schedule.every_days",
} as const satisfies Record<string, MessageKey>;

const REASON_KEYS: Record<ScheduleReason, MessageKey> = {
  user: "chat_schedule.reason.user",
  busy: "chat_schedule.reason.busy",
  daily_limit: "chat_schedule.reason.daily_limit",
  cost_unknown: "chat_schedule.reason.cost_unknown",
  usage_limit: "chat_schedule.reason.usage_limit",
  balance: "chat_schedule.reason.balance",
  failures: "chat_schedule.reason.failures",
  archived: "chat_schedule.reason.archived",
  no_access: "chat_schedule.reason.no_access",
  shared: "chat_schedule.reason.shared",
  stopped: "chat_schedule.reason.stopped",
  done: "chat_schedule.reason.done",
  failed: "chat_schedule.reason.failed",
  max_runs: "chat_schedule.reason.max_runs",
  end_date: "chat_schedule.reason.end_date",
};

const STATUS_KEYS = {
  active: "chat_schedule.status.active",
  paused: "chat_schedule.status.paused",
  ended: "chat_schedule.status.ended",
} as const satisfies Record<ChatSchedule["status"], MessageKey>;

/** How often the schedule runs, in words; a rule in another zone than the viewer's names it. */
export function repeatText(
  schedule: Pick<ChatSchedule, "kind" | "interval_seconds" | "rule" | "timezone">,
): string {
  if (schedule.kind === "self_paced") return msg("chat_schedule.self_paced");
  if (schedule.kind === "calendar" && schedule.rule) {
    const { key, params } = scheduleSummary(schedule.rule, getActiveIntlLocale());
    const text = formatMsg(key, params);
    return schedule.timezone === browserTimeZone()
      ? text
      : formatMsg("continuous_tab.schedule.in_zone", {
          schedule: text,
          timezone: schedule.timezone,
        });
  }
  if (schedule.kind === "interval" && schedule.interval_seconds) {
    const { unit, count } = intervalParts(schedule.interval_seconds);
    return formatMsg(INTERVAL_KEYS[unit], { count });
  }
  return msg("chat_schedule.once");
}

/** A moment in the viewer's own zone, such as "Dec 24, 9:00 AM". */
function moment(iso: string): string {
  return new Date(iso).toLocaleString(getActiveIntlLocale(), {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

/** When the next run starts. */
export function nextText(iso: string): string {
  return formatMsg("chat_schedule.next", { when: moment(iso) });
}

/** How often it runs, where, and with which rights. */
export function ruleText(schedule: ChatSchedule): string {
  const mode = knownChatMode(schedule.trust_mode);
  return [
    repeatText(schedule),
    schedule.target === "new_chat" ? msg("chat_schedule.new_chat") : null,
    mode ? CHAT_MODE_LABEL[mode]() : schedule.trust_mode,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Says that the shown amounts miss a run, unless the state line already does. */
function unknownCostText(schedule: ChatSchedule): string | null {
  if (!schedule.cost_unknown) return null;
  if (!schedule.running && scheduleReason(schedule) === "cost_unknown") return null;
  return msg("chat_schedule.cost_unknown");
}

/** What went wrong, in the viewer's words: the server stores codes and raw errors. */
function errorText(schedule: ChatSchedule): string | null {
  const error = schedule.last_error;
  if (!error || schedule.status === "active") return null;
  // The note about the unknown cost already names the interruption.
  if (error === "interrupted" && schedule.cost_unknown) return null;
  if (error === "timeout") return msg("chat_schedule.error.timeout");
  if (error === "interrupted") return msg("chat_schedule.error.interrupted");
  return msg("chat_schedule.error.other");
}

/** What the schedule does now: it runs, waits for its next time, or says why it stopped. */
export function stateText(schedule: ChatSchedule): string {
  if (schedule.running) return msg("chat_schedule.running");
  const reason = scheduleReason(schedule);
  const why = reason ? msg(REASON_KEYS[reason]) : null;
  if (schedule.status !== "active") return why ?? msg(STATUS_KEYS[schedule.status]);
  const next = schedule.next_at ? nextText(schedule.next_at) : null;
  return [why, next].filter(Boolean).join(" ") || msg("chat_schedule.status.active");
}

/** The number of runs, the end and today's cost against its limit. */
function limitText(schedule: ChatSchedule): string {
  const locale = getActiveIntlLocale();
  const spent = formatCentsUsd(schedule.spent_today_cents, locale);
  const parts: string[] = [];
  if (schedule.kind !== "once") {
    parts.push(
      schedule.max_runs === null
        ? formatMsg("chat_schedule.runs", { done: schedule.run_count })
        : formatMsg("chat_schedule.runs_of", { done: schedule.run_count, max: schedule.max_runs }),
      schedule.ends_at
        ? formatMsg("chat_schedule.ends", {
            date: new Date(schedule.ends_at).toLocaleDateString(locale, {
              month: "short",
              day: "numeric",
              year: "numeric",
            }),
          })
        : msg("chat_schedule.no_end"),
    );
  }
  parts.push(
    schedule.daily_limit_cents === null
      ? formatMsg("chat_schedule.today_no_limit", { spent })
      : formatMsg("chat_schedule.today_of", {
          spent,
          limit: formatCentsUsd(schedule.daily_limit_cents, locale),
        }),
  );
  return parts.join(" · ");
}

function failed(error: unknown) {
  toast.error((error instanceof Error && error.message) || msg("chat_schedule.action_failed"));
}

/** The buttons of one schedule: Stop while it runs, else Pause or Resume; and Delete. */
export function ScheduleActions({
  schedule,
  source,
  children,
}: {
  schedule: ChatSchedule;
  source: ApiSource;
  /** More buttons, before Delete. */
  children?: React.ReactNode;
}) {
  const [busy, setBusy] = React.useState(false);
  const [confirming, setConfirming] = React.useState(false);
  const run = (work: () => Promise<void>) => {
    setBusy(true);
    work()
      .catch(failed)
      .finally(() => setBusy(false));
  };
  const button = (action: ScheduleAction, Icon: typeof Play, label: string) => (
    <Button
      type="button"
      variant="ghost"
      size="icon-xs"
      aria-label={label}
      disabled={busy}
      onClick={() => run(() => actOnSchedule(source, schedule.id, action))}
    >
      <Icon aria-hidden />
    </Button>
  );
  const finished = schedule.kind === "once" && schedule.reason === "done";
  return (
    <span className="flex shrink-0 items-center gap-0.5">
      {schedule.running
        ? button("stop", Square, msg("chat_schedule.stop"))
        : schedule.status === "active"
          ? button("pause", Pause, msg("chat_schedule.pause"))
          : !finished && button("resume", Play, msg("chat_schedule.resume"))}
      {children}
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={msg("chat_schedule.delete")}
        disabled={busy}
        onClick={() => setConfirming(true)}
      >
        <Trash aria-hidden />
      </Button>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        variant="danger"
        title={msg("chat_schedule.delete_title")}
        description={formatMsg("chat_schedule.delete_body", { title: schedule.title })}
        confirmLabel={msg("chat_schedule.delete")}
        cancelLabel={msg("settings.secrets.cancel")}
        onConfirm={() => {
          setConfirming(false);
          run(() => deleteSchedule(source, schedule.id));
        }}
      />
    </span>
  );
}

/** The user's own change of the end and the limits. An empty field means no limit. */
function LimitsForm({
  schedule,
  source,
  onClose,
}: {
  schedule: ChatSchedule;
  source: ApiSource;
  onClose: () => void;
}) {
  // The values from when the form opened: a run or another device can change the row under it.
  const [first] = React.useState({
    maxRuns: schedule.max_runs,
    endDay: schedule.ends_at ? toISODate(new Date(schedule.ends_at)) : null,
    daily: schedule.daily_limit_cents,
  });
  const [maxRuns, setMaxRuns] = React.useState(first.maxRuns);
  const [endDay, setEndDay] = React.useState(first.endDay);
  const [daily, setDaily] = React.useState(first.daily);
  const [saving, setSaving] = React.useState(false);
  const repeats = schedule.kind !== "once";

  const save = () => {
    setSaving(true);
    // Only what changed goes out: an untouched end keeps its exact time.
    changeScheduleLimits(source, schedule.id, {
      ...(maxRuns !== first.maxRuns ? { max_runs: maxRuns } : {}),
      ...(endDay !== first.endDay ? { ends_at: endDay ? endOfDay(endDay) : null } : {}),
      ...(daily !== first.daily ? { daily_limit_cents: daily } : {}),
    })
      .then(onClose, failed)
      .finally(() => setSaving(false));
  };

  return (
    <div className="space-y-2 border-t border-border/60 pt-2" data-testid="schedule-limits">
      <div className="grid gap-2 sm:grid-cols-3">
        {repeats && (
          <>
            <label className="space-y-1 text-xs text-muted-foreground">
              <span>{msg("chat_schedule.limit.runs")}</span>
              <NumberInput
                size="sm"
                min={1}
                max={10_000}
                value={maxRuns ?? ""}
                onChange={setMaxRuns}
                onClear={() => setMaxRuns(null)}
                aria-label={msg("chat_schedule.limit.runs")}
              />
            </label>
            <div className="space-y-1 text-xs text-muted-foreground">
              <span>{msg("chat_schedule.limit.end")}</span>
              <AppDatePicker
                value={endDay}
                onChange={setEndDay}
                min={toISODate(new Date())}
                placeholder={msg("chat_schedule.no_end")}
                ariaLabel={msg("chat_schedule.limit.end")}
              />
            </div>
          </>
        )}
        <label className="space-y-1 text-xs text-muted-foreground">
          <span>{msg("chat_schedule.limit.daily")}</span>
          <NumberInput
            size="sm"
            min={0.01}
            max={10_000}
            step={0.5}
            value={daily === null ? "" : daily / 100}
            onChange={(usd) => setDaily(Math.max(1, Math.round(usd * 100)))}
            onClear={() => setDaily(null)}
            aria-label={msg("chat_schedule.limit.daily")}
          />
        </label>
      </div>
      <div className="flex flex-wrap items-center justify-end gap-2">
        <p className="min-w-0 flex-1 text-xs text-muted-foreground">
          {msg("chat_schedule.limit.hint")}
        </p>
        <Button type="button" variant="ghost" size="xs" disabled={saving} onClick={onClose}>
          {msg("settings.secrets.cancel")}
        </Button>
        <Button type="button" size="xs" disabled={saving} onClick={save}>
          {msg("agent.tool.request_secret.confirm")}
        </Button>
      </div>
    </div>
  );
}

/**
 * One schedule with everything the user needs to control it: what it does,
 * how often, its next run, its limits, and the buttons. The chat's card and
 * the list of all schedules both show it.
 */
export function ScheduleItem({
  schedule,
  source,
  deleted = false,
  children,
}: {
  schedule: ChatSchedule;
  source: ApiSource;
  /** The schedule is gone from the server, so only its words stay. */
  deleted?: boolean;
  children?: React.ReactNode;
}) {
  const [editing, setEditing] = React.useState(false);
  const Kind = schedule.kind === "once" ? Clock : Repeat;
  // What the agent wrote as the title can equal the prompt; one of them is enough.
  const prompt = schedule.prompt.trim() === schedule.title.trim() ? null : schedule.prompt;
  const problems = [unknownCostText(schedule), errorText(schedule)].filter((text) => text !== null);
  return (
    <div className="w-full space-y-1.5 text-start">
      <div className="flex items-center gap-2">
        <Kind className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <span dir="auto" className="min-w-0 flex-1 truncate text-sm font-medium text-foreground">
          {schedule.title}
        </span>
        {schedule.needs_user && !deleted && (
          <Badge variant="secondary" size="sm">
            {msg("chat_schedule.needs_user")}
          </Badge>
        )}
        <Badge variant="secondary" size="sm" role="status">
          {deleted
            ? msg("chat_schedule.status.deleted")
            : schedule.running
              ? msg("chat_schedule.running")
              : msg(STATUS_KEYS[schedule.status])}
        </Badge>
      </div>
      {prompt && (
        <p dir="auto" className="line-clamp-2 whitespace-pre-wrap text-xs text-foreground/70">
          {prompt}
        </p>
      )}
      <p className="text-xs text-muted-foreground">{ruleText(schedule)}</p>
      {!deleted && (
        <>
          {!schedule.running && (
            <p className="text-xs text-foreground/80">{stateText(schedule)}</p>
          )}
          {problems.map((text) => (
            <p key={text} className="text-xs text-destructive">
              {text}
            </p>
          ))}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="min-w-0 flex-1 basis-48 text-xs tabular-nums text-muted-foreground">
              {limitText(schedule)}
            </span>
            {children}
            <ScheduleActions schedule={schedule} source={source}>
              <Button
                type="button"
                variant="ghost"
                size="icon-xs"
                aria-label={msg("chat_schedule.edit_limits")}
                aria-expanded={editing}
                onClick={() => setEditing((open) => !open)}
              >
                <PencilSimple aria-hidden />
              </Button>
            </ScheduleActions>
          </div>
          {editing && (
            <LimitsForm schedule={schedule} source={source} onClose={() => setEditing(false)} />
          )}
          {source === "local" && isLocalMode() && schedule.status === "active" && (
            <p className="text-xs text-muted-foreground">{msg("chat_schedule.app_open")}</p>
          )}
        </>
      )}
    </div>
  );
}
