"use client";

import * as React from "react";
import { toast } from "react-toastify";

import type { ApiSource } from "@/shared/lib/api-route";
import { CHAT_MODE_LABEL, knownChatMode } from "@/shared/lib/chat-mode";
import { formatMsg, msg, type MessageKey } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { browserTimeZone, defaultRule, localSlot, onceRule } from "@/shared/lib/schedule-rule";
import { scheduleShows, type ScheduleShows } from "@/shared/lib/schedule-state";
import type { ScheduleRule } from "@/shared/types/continuous";
import {
  ArrowSquareOut,
  Clock,
  ClockCounterClockwise,
  Repeat,
  Square,
} from "@/shared/ui/icons";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { Switch } from "@/shared/ui/primitives/switch";
import { describeSchedule, formatWhen, type ScheduleWords } from "@/shared/ui/schedule/schedule-editor";
import {
  DeleteButton,
  RunNowButton,
  ScheduleNote,
  ScheduleState,
  ScheduleTimes,
  SettingRow,
} from "@/shared/ui/schedule/schedule-parts";

import {
  intervalParts,
  scheduleReason,
  type ChatSchedule,
  type ScheduleReason,
  type ScheduleRun,
} from "../lib/chat-schedules";
import {
  actOnSchedule,
  changeScheduleTimes,
  deleteSchedule,
} from "../lib/chat-schedules-api";

const INTERVAL_KEYS = {
  minutes: "chat_schedule.every_minutes",
  hours: "chat_schedule.every_hours",
  days: "chat_schedule.every_days",
} as const satisfies Record<string, MessageKey>;

const REASON_KEYS: Record<ScheduleReason, MessageKey> = {
  user: "chat_schedule.reason.user",
  missed: "schedule.ended.missed",
  busy: "chat_schedule.reason.busy",
  hour_limit: "chat_schedule.reason.hour_limit",
  usage_limit: "chat_schedule.reason.usage_limit",
  balance: "chat_schedule.reason.balance",
  failed: "chat_schedule.reason.failed",
  stopped: "chat_schedule.reason.stopped",
  done: "continuous_tab.status.completed",
  expired: "chat_schedule.reason.expired",
  shared: "chat_schedule.reason.shared",
  archived: "chat_schedule.reason.archived",
  no_access: "chat_schedule.reason.no_access",
};

const OUTCOME_KEYS: Partial<Record<string, MessageKey>> = {
  ok: "chat_schedule.outcome.ok",
  failed: "continuous_tab.cycle.failed",
  stopped: "chat_schedule.outcome.stopped",
  interrupted: "chat_schedule.error.interrupted",
  usage_limit: "chat_schedule.outcome.usage_limit",
  balance: "chat_schedule.outcome.balance",
  busy: "chat_schedule.outcome.busy",
  skipped: "continuous_tab.cycle.skipped",
};

const LABEL_KEYS: Record<ScheduleShows<ScheduleReason>["label"], MessageKey> = {
  running: "chat_schedule.running",
  active: "chat_schedule.status.active",
  paused: "chat_schedule.status.paused",
  ended: "chat_schedule.status.ended",
  completed: "continuous_tab.status.completed",
  waiting: "continuous_tab.status.waiting",
  not_started: "continuous_tab.status.ended",
};

function chatShows(schedule: ChatSchedule): ScheduleShows<ScheduleReason> {
  return scheduleShows({
    kind: schedule.kind,
    status: schedule.status,
    reason: scheduleReason(schedule),
    running: schedule.running,
    waits: schedule.run_waits,
    endsAt: schedule.ends_at,
  });
}

/** What the shared schedule editor says for a chat: each time is a run. */
function runWords(): ScheduleWords {
  return {
    label: msg("sidebar.filter.automation"),
    none: msg("chat_schedule.calendar.no_run"),
    count: (count) => formatMsg("chat_schedule.calendar.runs", { count }),
  };
}

/**
 * The one-time rule of a schedule; null when its time is not known. An older
 * server sends only the next time, so after the run its start stands for it. A run by hand does not.
 */
function oneTimeRule(schedule: RepeatFacts): ScheduleRule | null {
  const ran = schedule.runs?.find((run) => !run.by_hand)?.at ?? schedule.last_run_at;
  const at = schedule.next_at ?? schedule.run_at ?? ran;
  return at ? onceRule(localSlot(new Date(at), schedule.timezone), schedule.timezone) : null;
}

type RepeatFacts = Pick<ChatSchedule, "kind" | "interval_seconds" | "rule" | "timezone"> &
  Partial<Pick<ChatSchedule, "next_at" | "run_at" | "runs" | "last_run_at">>;

/** When the schedule runs, in words. */
export function repeatText(schedule: RepeatFacts): string {
  if (schedule.kind === "self_paced") return msg("chat_schedule.self_paced");
  if (schedule.kind === "calendar" && schedule.rule) {
    return describeSchedule({ ...schedule.rule, timezone: schedule.timezone });
  }
  if (schedule.kind === "interval" && schedule.interval_seconds) {
    const { unit, count } = intervalParts(schedule.interval_seconds);
    return formatMsg(INTERVAL_KEYS[unit], { count });
  }
  const once = oneTimeRule(schedule);
  return once ? describeSchedule(once) : msg("chat_schedule.once");
}

/** When the next run starts. */
export function nextText(iso: string): string {
  return formatMsg("chat_schedule.next", { when: formatWhen(iso) });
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

/** What went wrong in a run, in the viewer's words: the server stores codes and raw errors. */
function runError(error: string): string {
  if (error === "timeout") return msg("chat_schedule.error.timeout");
  if (error === "interrupted") return msg("chat_schedule.error.interrupted");
  return msg("chat_schedule.error.other");
}

/** Nothing tries a schedule that ended again by itself, so these say what the user can do. */
const END_KEYS: Partial<Record<ScheduleReason, MessageKey>> = {
  balance: "schedule.ended.balance",
  usage_limit: "schedule.ended.usage_limit",
};

/** What the schedule does now: it runs, waits for its next time, or says why it stopped. */
export function stateText(schedule: ChatSchedule): string {
  const { label, why, next } = chatShows(schedule);
  const key = why && ((schedule.status === "ended" && END_KEYS[why]) || REASON_KEYS[why]);
  const parts = [
    key ? msg(key) : null,
    next && schedule.next_at ? nextText(schedule.next_at) : null,
  ];
  return parts.filter(Boolean).join(" ") || msg(LABEL_KEYS[label]);
}

/** The day a loop ends; null for a schedule without an end. */
function endText(schedule: ChatSchedule): string | null {
  if (!schedule.ends_at) return null;
  const date = new Date(schedule.ends_at).toLocaleDateString(getActiveIntlLocale(), {
    dateStyle: "medium",
  });
  return formatMsg("chat_schedule.ends", { date });
}

/** How a run ended, or that it still waits or goes on. */
function outcomeText(run: ScheduleRun, running: boolean): string {
  if (run.outcome === null) {
    return msg(running ? "continuous_tab.cycle.optimizing" : "continuous_tab.status.waiting");
  }
  if (run.outcome === "failed" && run.error) return runError(run.error);
  return msg(OUTCOME_KEYS[run.outcome] ?? "continuous_tab.cycle.failed");
}

function failed(error: unknown) {
  toast.error((error instanceof Error && error.message) || msg("chat_schedule.action_failed"));
}

/**
 * What the time editor starts from; null when the times cannot change. The
 * agent alone sets a fixed interval, which no rule can show, so a change of one
 * starts from the default times. A one-time run takes new times also after it ran.
 */
function editableRule(schedule: ChatSchedule): ScheduleRule | null {
  if (!chatShows(schedule).edit) return null;
  if (schedule.kind === "once") return oneTimeRule(schedule);
  if (schedule.kind === "interval") return defaultRule(browserTimeZone());
  return schedule.rule && { ...schedule.rule, timezone: schedule.timezone };
}

/**
 * One write at a time: the controls wait for its answer, and a toast tells how it went.
 * The switch alone shows its new side, `moved`, before the answer.
 */
export function useScheduleWrite() {
  const [busy, setBusy] = React.useState(false);
  const [moved, setMoved] = React.useState<boolean | null>(null);
  const run = (work: () => Promise<void>, success?: MessageKey, on: boolean | null = null) => {
    setBusy(true);
    setMoved(on);
    work()
      .then(() => {
        if (success) toast.success(msg(success));
      })
      .catch(failed)
      .finally(() => {
        setBusy(false);
        setMoved(null);
      });
  };
  return { busy, moved, run };
}

type ScheduleWrite = ReturnType<typeof useScheduleWrite>;

/** Stop while a run is on, else the switch that pauses and resumes. What is over for good has none. */
export function ScheduleControl({
  schedule,
  source,
  busy,
  moved,
  run,
}: { schedule: ChatSchedule; source: ApiSource } & ScheduleWrite) {
  if (schedule.running) {
    return (
      <Button
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={msg("chat_schedule.stop")}
        disabled={busy}
        onClick={() => run(() => actOnSchedule(source, schedule.id, "stop"))}
      >
        <Square aria-hidden />
      </Button>
    );
  }
  const { toggle } = chatShows(schedule);
  if (!toggle) return null;
  return (
    <Switch
      checked={moved ?? toggle === "on"}
      // The moved switch keeps its color and the focus; it ignores a second click.
      disabled={busy && moved === null}
      aria-busy={moved !== null || undefined}
      onCheckedChange={(on) => {
        if (busy) return;
        run(
          () => actOnSchedule(source, schedule.id, on ? "resume" : "pause"),
          on ? "continuous_tab.toast.resumed" : "continuous_tab.toast.paused",
          on,
        );
      }}
      aria-label={msg("continuous_tab.toggle")}
    />
  );
}

/** Delete for a chat's schedule: the conversations of its runs stay. */
export function ScheduleDelete({
  schedule,
  source,
  busy,
  run,
  iconOnly,
  onAsk,
}: {
  schedule: ChatSchedule;
  source: ApiSource;
  iconOnly?: boolean;
  onAsk?: (asking: boolean) => void;
} & ScheduleWrite) {
  return (
    <DeleteButton
      busy={busy}
      iconOnly={iconOnly}
      onAsk={onAsk}
      note={msg("chat_schedule.delete_note")}
      onDelete={() =>
        run(() => deleteSchedule(source, schedule.id), "continuous_tab.toast.deleted")
      }
    />
  );
}

/** The last runs, the newest first; a run in its own chat opens that chat. */
function RecentRuns({
  schedule,
  onOpenChat,
}: {
  schedule: ChatSchedule;
  onOpenChat?: (conversationId: string) => void;
}) {
  if (!schedule.runs?.length) return null;
  return (
    <SettingRow
      icon={ClockCounterClockwise}
      label={msg("chat_schedule.recent")}
      compact
    >
      <ul className="space-y-1 text-xs">
        {schedule.runs.map((run) => {
          const chat = schedule.target === "new_chat" ? run.conversation_id : null;
          return (
            <li key={run.at} className="flex items-center justify-between gap-3">
              <span className="text-muted-foreground tabular-nums">
                {[formatWhen(run.at), run.by_hand ? msg("chat_schedule.by_hand") : null]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
              <span className="flex min-w-0 items-center gap-1 text-end">
                {outcomeText(run, schedule.running)}
                {chat && onOpenChat && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-xs"
                    aria-label={msg("chat_schedule.open_chat")}
                    onClick={() => onOpenChat(chat)}
                  >
                    <ArrowSquareOut aria-hidden />
                  </Button>
                )}
              </span>
            </li>
          );
        })}
      </ul>
    </SettingRow>
  );
}

/**
 * One schedule with everything the user needs to control it: what it does,
 * its state and next run, its times, its last runs, and the controls, from the
 * same parts as a scheduled optimization. The chat's card and the list of all
 * schedules both show it.
 */
export function ScheduleItem({
  schedule,
  source,
  deleted = false,
  onOpenChat,
  children,
}: {
  schedule: ChatSchedule;
  source: ApiSource;
  /** The schedule is gone from the server, so only its words stay. */
  deleted?: boolean;
  /** Opens the chat of one run; only the list of all schedules can. */
  onOpenChat?: (conversationId: string) => void;
  children?: React.ReactNode;
}) {
  const write = useScheduleWrite();
  const Kind = schedule.kind === "once" ? Clock : Repeat;
  // What the agent wrote as the title can equal the prompt; one of them is enough.
  const prompt = schedule.prompt.trim() === schedule.title.trim() ? null : schedule.prompt;
  const shows = chatShows(schedule);
  // A live schedule goes on; its last runs already say what went wrong.
  const problem = schedule.last_error && !shows.live ? runError(schedule.last_error) : null;
  const label = msg(deleted ? "chat_schedule.status.deleted" : LABEL_KEYS[shows.label]);
  const text = stateText(schedule);
  const state = deleted || text === label ? null : text;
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
      </div>
      {prompt && (
        <p dir="auto" className="line-clamp-2 whitespace-pre-wrap text-xs text-foreground/70">
          {prompt}
        </p>
      )}
      <div role="status">
        <ScheduleState
          tone={!deleted && shows.live ? "success" : "muted"}
          label={label}
          // The next run of a schedule that simply goes on; anything else is in plain sight.
          hint={shows.why ? null : state}
        >
          {!deleted && (
            <span className="flex shrink-0 items-center gap-2">
              <RunNowButton
                disabled={write.busy || !shows.runNow}
                onRun={() =>
                  write.run(
                    () => actOnSchedule(source, schedule.id, "run"),
                    "chat_schedule.toast.run_now",
                  )
                }
              />
              <ScheduleControl schedule={schedule} source={source} {...write} />
            </span>
          )}
        </ScheduleState>
      </div>
      {shows.why && state && <ScheduleNote>{state}</ScheduleNote>}
      {schedule.run_waits && !schedule.running && !deleted && (
        <ScheduleNote>{msg("chat_schedule.run_waits")}</ScheduleNote>
      )}
      {!deleted &&
        problem && <p className="text-xs text-destructive">{problem}</p>}
      <dl className="divide-y divide-border/50">
        <ScheduleTimes
          words={runWords()}
          text={[ruleText(schedule), endText(schedule)].filter(Boolean).join(" · ")}
          rule={deleted ? null : editableRule(schedule)}
          keeps={schedule.kind === "interval" ? repeatText(schedule) : undefined}
          busy={write.busy}
          idPrefix={`chat-schedule-${schedule.id}`}
          compact
          onSave={(rule, close) =>
            write.run(
              () => changeScheduleTimes(source, schedule.id, rule).then(close),
              "continuous_tab.toast.schedule_saved",
            )
          }
        />
        {!deleted && <RecentRuns schedule={schedule} onOpenChat={onOpenChat} />}
      </dl>
      {!deleted && (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <ScheduleDelete schedule={schedule} source={source} {...write} />
          {children}
        </div>
      )}
      {!deleted && source === "local" && isLocalMode() && schedule.status === "active" && (
        <p className="text-xs text-muted-foreground">{msg("chat_schedule.app_open")}</p>
      )}
    </div>
  );
}
