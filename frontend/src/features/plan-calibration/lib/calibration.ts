import type { MessageKey } from "@/shared/lib/messages";

export type CalibrationStatus = "idle" | "running" | "done" | "inconclusive" | "failed";

/** How much of one plan limit one million tokens of one model used, in percent of that limit. */
export interface CalibrationRate {
  cli: "codex" | "claude";
  /** `weekly`, or `model:<name>` for a limit that covers only some models. */
  limit: string;
  model: string;
  percent_per_million_tokens: number;
  measured_at: string;
}

/** The chat of a CLI process a calibration stops, as its card shows it. */
export interface CliSessionSummary {
  title: string | null;
  folder: string | null;
  last_user_message: string | null;
  message_count: number;
  updated_at: string;
}

/** A Skynet run or a CLI process on this Mac that a calibration stops. */
export interface CalibrationStop {
  kind: "skynet_run" | "cli_process";
  label: string;
  pid: number | null;
  /** The process's chat; null for a run, or a process with no chat file. */
  session?: CliSessionSummary | null;
}

/** A user or assistant text; `clipped` marks a text the backend shortened. */
export interface CliChatText {
  role: "user" | "assistant";
  text: string;
  clipped: boolean;
}

/** A tool call with its output; `output` is null until the tool answers. */
export interface CliChatTool {
  role: "tool";
  id: string;
  name: string;
  input: string;
  output: string | null;
  is_error: boolean;
  clipped: boolean;
}

export type CliChatMessage = CliChatText | CliChatTool;

/** `GET /local/plan-calibration/sessions/{pid}/chat`: the newest messages of `total`. */
export interface CliSessionChat extends CliSessionSummary {
  cli: string;
  messages: CliChatMessage[];
  total: number;
}

/** `GET /local/plan-calibration`. */
export interface CalibrationState {
  status: CalibrationStatus;
  started_at: string | null;
  finished_at: string | null;
  interval_days: number | null;
  next_run_at: string | null;
  rates: CalibrationRate[];
  would_stop: CalibrationStop[];
}

/** The 409 code submit and CLI calls get while a calibration runs. */
export const CALIBRATION_IN_PROGRESS = "calibration.in_progress";

// The backend measures for minutes, so a 3 s poll shows the end soon enough.
export const CALIBRATION_POLL_MS = 3_000;

export const MODEL_LIMIT_PREFIX = "model:";

/** The schedule choices, as `interval_days`; `null` is off. */
export const SCHEDULE_DAYS: ReadonlyArray<number | null> = [null, 1, 7, 14, 30];

export const SCHEDULE_KEYS: Record<string, MessageKey> = {
  off: "planCalibration.schedule.off",
  "1": "planCalibration.schedule.daily",
  "7": "planCalibration.schedule.days7",
  "14": "planCalibration.schedule.days14",
  "30": "planCalibration.schedule.days30",
};

/** The segment value of an `interval_days`: `off`, or the day count; an unknown count matches no segment. */
export function scheduleValue(days: number | null): string | null {
  if (days === null) return "off";
  return SCHEDULE_DAYS.includes(days) ? String(days) : null;
}

/** The `interval_days` a schedule segment value sends. */
export function scheduleDays(value: string): number | null {
  return value === "off" ? null : Number(value);
}

/** The time of the newest measured rate, or `null` when there is no rate. */
export function lastMeasuredAt(rates: readonly CalibrationRate[]): string | null {
  let latest: string | null = null;
  for (const rate of rates) {
    if (latest === null || Date.parse(rate.measured_at) > Date.parse(latest)) latest = rate.measured_at;
  }
  return latest;
}

/** Format a percent of a limit with up to two decimals, as `0.35%`. */
export function formatRatePercent(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 2 }).format(value / 100);
}

/** Format a backend ISO time as a date and time, or `null` when it does not parse. */
export function formatWhen(iso: string | null, locale: string): string | null {
  if (!iso) return null;
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(time);
}

/** Format a backend ISO time as a date only, or `null` when it does not parse. */
export function formatDate(iso: string | null, locale: string): string | null {
  if (!iso) return null;
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium" }).format(time);
}
