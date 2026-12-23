/*
 * Pure view helpers for a chat's schedules: what the server sends, and how
 * the card, the strip and the list say it.
 */

import type { ScheduleRule } from "@/shared/types/continuous";

export type ScheduleReason =
  | "user"
  | "busy"
  | "daily_limit"
  | "cost_unknown"
  | "usage_limit"
  | "balance"
  | "failures"
  | "archived"
  | "no_access"
  | "shared"
  | "stopped"
  | "done"
  | "failed"
  | "max_runs"
  | "end_date";

const REASONS: ReadonlySet<string> = new Set<ScheduleReason>([
  "user",
  "busy",
  "daily_limit",
  "cost_unknown",
  "usage_limit",
  "balance",
  "failures",
  "archived",
  "no_access",
  "shared",
  "stopped",
  "done",
  "failed",
  "max_runs",
  "end_date",
]);

/** One schedule as the server sends it (`schedule_view` in `schedule_tools.py`). */
export interface ChatSchedule {
  id: string;
  conversation_id: string;
  title: string;
  prompt: string;
  kind: "interval" | "calendar" | "self_paced" | "once";
  target: "chat" | "new_chat";
  interval_seconds: number | null;
  rule: ScheduleRule | null;
  timezone: string;
  status: "active" | "paused" | "ended";
  reason: string | null;
  running: boolean;
  next_at: string | null;
  last_run_at: string | null;
  last_conversation_id: string | null;
  run_count: number;
  max_runs: number | null;
  ends_at: string | null;
  daily_limit_cents: number | null;
  spent_today_cents: number;
  total_cents: number;
  /** A run was lost, and nobody knows its cost yet; the amounts do not hold it. */
  cost_unknown: boolean;
  last_error: string | null;
  needs_user: boolean;
  trust_mode: string;
  created_at: string | null;
}

/** The limits the user can change; a null removes one. */
export interface ScheduleLimits {
  max_runs?: number | null;
  ends_at?: string | null;
  daily_limit_cents?: number | null;
}

/**
 * Read the schedule in a tool result.
 *
 * Args:
 *   value: The result of a schedule tool; the live stream can send it as JSON text.
 *
 * Returns:
 *   The schedule, or null for a refusal or an error.
 */
export function toolSchedule(value: unknown): ChatSchedule | null {
  let result = value;
  if (typeof result === "string") {
    try {
      result = JSON.parse(result);
    } catch {
      return null;
    }
  }
  if (typeof result !== "object" || result === null) return null;
  const schedule = (result as { schedule?: unknown }).schedule;
  if (typeof schedule !== "object" || schedule === null) return null;
  const { id, conversation_id: chat, kind } = schedule as Partial<ChatSchedule>;
  return typeof id === "string" && typeof chat === "string" && typeof kind === "string"
    ? (schedule as ChatSchedule)
    : null;
}

/** The interval in its largest whole unit. */
export function intervalParts(seconds: number): { unit: "minutes" | "hours" | "days"; count: number } {
  if (seconds % 86_400 === 0) return { unit: "days", count: seconds / 86_400 };
  if (seconds % 3600 === 0) return { unit: "hours", count: seconds / 3600 };
  return { unit: "minutes", count: Math.round(seconds / 60) };
}

/** Why the schedule waits, paused or ended; null when there is nothing to say. */
export function scheduleReason(schedule: ChatSchedule): ScheduleReason | null {
  return schedule.reason !== null && REASONS.has(schedule.reason)
    ? (schedule.reason as ScheduleReason)
    : null;
}

/** The schedules of one chat that the strip shows: not ended, or ended while a turn still runs. */
export function chatSchedules(
  schedules: readonly ChatSchedule[],
  conversationId: string | null,
): ChatSchedule[] {
  return schedules.filter(
    (s) => s.conversation_id === conversationId && (s.status !== "ended" || s.running),
  );
}

const STATUS_ORDER = { active: 0, paused: 1, ended: 2 } as const;

/** Active first by next run, then paused, then ended with the newest first. */
export function sortSchedules(schedules: readonly ChatSchedule[]): ChatSchedule[] {
  const time = (iso: string | null) => (iso ? Date.parse(iso) : 0);
  return [...schedules].sort(
    (a, b) =>
      STATUS_ORDER[a.status] - STATUS_ORDER[b.status] ||
      (a.status === "active"
        ? time(a.next_at) - time(b.next_at)
        : time(b.created_at) - time(a.created_at)),
  );
}

/** The last moment of a picked day in the viewer's zone, as the server reads it. */
export function endOfDay(day: string): string {
  return new Date(`${day}T23:59:59`).toISOString();
}
