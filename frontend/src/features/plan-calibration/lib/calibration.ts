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
  /** How the rate was fitted; `kinds` fits each token kind's ratio. */
  method?: string;
  /** The relative error bound of the rate, as a fraction (0.1 is ±10%). */
  error_bound?: number;
  /** The plan percent points the calibration spent on this model. */
  points_spent?: number;
}

/** A model the card lists; `default` is the CLI's default model, which every calibration measures. */
export interface CalibrationModel {
  cli: "codex" | "claude";
  model: string;
  default: boolean;
}

/** The chat of a CLI process a calibration stops, as its card shows it. */
export interface CliSessionSummary {
  title: string | null;
  message_count: number;
  updated_at: string;
  /** The chat file on this Mac. */
  path: string;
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
  rates: CalibrationRate[];
  /** Each CLI's fitted ratio for each token kind. */
  kind_ratios: Record<string, Record<string, number>>;
  /** The selectable models of each signed-in CLI, the default first. */
  models: CalibrationModel[];
  /** The most plan percent points a calibration spends on one model. */
  max_points_per_model: number;
  would_stop: CalibrationStop[];
}

/** The 409 code submit and CLI calls get while a calibration runs. */
export const CALIBRATION_IN_PROGRESS = "calibration.in_progress";

// The backend measures for minutes, so a 3 s poll shows the end soon enough.
export const CALIBRATION_POLL_MS = 3_000;

export const MODEL_LIMIT_PREFIX = "model:";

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

/**
 * The rate to show for one model: its weekly plan rate, or `null` when it has none.
 * A model-limit rate is a share of another limit, so the row's plan-limit text would misstate it.
 */
export function modelRate(rates: readonly CalibrationRate[], cli: string, model: string): CalibrationRate | null {
  return rates.find((rate) => rate.cli === cli && rate.model === model && rate.limit === "weekly") ?? null;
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

/** The time from `start` to `end` (or to now) in seconds, whole minutes, or hours from one hour; `null` when a time does not parse. */
export function formatDuration(start: string | null, end: string | null, locale: string, now = Date.now()): string | null {
  if (!start) return null;
  const from = Date.parse(start);
  const to = end ? Date.parse(end) : now;
  if (Number.isNaN(from) || Number.isNaN(to)) return null;
  const seconds = Math.max(0, Math.round((to - from) / 1000));
  const minutes = Math.round(seconds / 60);
  const [value, unit] = seconds < 60 ? [seconds, "second"] : minutes < 60 ? [minutes, "minute"] : [seconds / 3600, "hour"];
  return new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "long", maximumFractionDigits: 1 }).format(value);
}
