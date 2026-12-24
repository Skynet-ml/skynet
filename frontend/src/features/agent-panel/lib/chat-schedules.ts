/*
 * Pure view helpers for a chat's schedules: what the server sends, and how
 * the card, the strip and the list say it.
 */

import type { ScheduleRule } from "@/shared/types/continuous";

const REASONS = [
  "user",
  "missed",
  "busy",
  "hour_limit",
  "usage_limit",
  "balance",
  "failed",
  "stopped",
  "done",
  "expired",
  "shared",
  "archived",
  "no_access",
] as const;

export type ScheduleReason = (typeof REASONS)[number];

/** One run in a schedule's history. */
export interface ScheduleRun {
  at: string;
  /** The user started it with Run now. */
  by_hand: boolean;
  /** Null while the run waits or goes on. */
  outcome: string | null;
  error: string | null;
  conversation_id: string | null;
}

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
  /** The set time of a one-time schedule, which Resume uses; an older server does not send it. */
  run_at?: string | null;
  last_run_at: string | null;
  last_conversation_id: string | null;
  run_count: number;
  /** A run the user started by hand waits for its turn. */
  run_waits: boolean;
  /** When a loop ends; null for a schedule without an end. */
  ends_at: string | null;
  total_cents: number;
  last_error: string | null;
  needs_user: boolean;
  trust_mode: string;
  created_at: string | null;
  /** The last runs, the newest first. The agent's tool result has none. */
  runs?: ScheduleRun[];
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
  return REASONS.find((reason) => reason === schedule.reason) ?? null;
}

/** The schedules of one chat that the strip shows: not ended, or ended while a turn runs or waits. */
export function chatSchedules(
  schedules: readonly ChatSchedule[],
  conversationId: string | null,
): ChatSchedule[] {
  return schedules.filter(
    (s) => s.conversation_id === conversationId && (s.status !== "ended" || s.running || s.run_waits),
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
