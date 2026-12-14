import type { CliProvider } from "@/features/billing";
import type { ApiSource } from "@/shared/lib/api-route";
import type { MessageKey } from "@/shared/lib/messages";

/** One window's totals, as `GET /local/cli-usage` sends them. */
export interface CliUsageTotals {
  calls: number;
  failed_calls: number;
  runs: number;
  input_tokens: number;
  output_tokens: number;
}

export type CliUsageWindow = "5h" | "7d";

export const CLI_USAGE_WINDOWS: readonly CliUsageWindow[] = ["5h", "7d"];

/** How much of one subscription window the whole account used, as the CLI reports it. */
export interface CliQuotaWindow {
  window: CliUsageWindow;
  used_percent: number;
  resets_at: string | null;
}

/** The account the CLI is signed in as; `plan` is the CLI's own plan name. */
export interface CliAccount {
  email: string;
  plan: string | null;
}

/** A limit that covers only some models, for example Claude's weekly Opus limit. */
export interface CliModelLimit {
  name: string;
  used_percent: number;
  resets_at: string | null;
}

/** The share of this week's use in one product, for example Claude Code. */
export interface CliProductShare {
  name: string;
  percent: number;
}

/** Codex's credits and limit resets. Each field is null when Codex does not send it. */
export interface CliCredits {
  balance: number | null;
  resets_available: number | null;
  resets_expire_at: string | null;
}

/**
 * The CLI's own sign-in, started from the app. `url` is the sign-in page the CLI printed.
 * `seconds_left` is the time until the backend stops that sign-in; a second click gets the first one's time left.
 */
export type CliLoginResult =
  | { status: "started"; url: string | null; seconds_left: number }
  | { status: "error"; url: null; seconds_left: null };

/** What `POST /local/cli-usage/{cli}/logout` answers. */
export type CliLogoutStatus = "signed_out" | "error";

// While a sign-in runs, the panel reads the status this often, so it turns green soon after the browser step.
export const SIGN_IN_POLL_MS = 3_000;

/** A sign-in the app started; `endsAt` is when the backend stops it, in epoch milliseconds. */
export interface CliSignIn {
  cli: CliProvider;
  endsAt: number;
}

/** The sign-in that a `started` answer describes, ending when the backend stops it. */
export function signInFrom(cli: CliProvider, result: { seconds_left: number }, now: number): CliSignIn {
  return { cli, endsAt: now + result.seconds_left * 1_000 };
}

/** Whether the panel still polls fast: the CLI still reports signed out, and the backend did not stop the sign-in. */
export function signInPollActive(report: CliUsageReport | null, signIn: CliSignIn, now: number): boolean {
  if (now >= signIn.endsAt) return false;
  return report?.clis.find((item) => item.cli === signIn.cli)?.quota.status === "reconnect";
}

/** The sign-in that is left after a sign-out of `cli`: the backend stops only that CLI's sign-in. */
export function afterSignOut(current: CliSignIn | null, cli: CliProvider): CliSignIn | null {
  return current?.cli === cli ? null : current;
}

/** The report with `cli` shown as signed out, so the panel shows a sign-out before the next read. */
export function markSignedOut(
  report: CliUsageReport | null,
  cli: CliProvider,
): CliUsageReport | null {
  if (report === null) return null;
  return {
    ...report,
    clis: report.clis.map((item) =>
      item.cli === cli ? { ...item, quota: { status: "reconnect", windows: [] } } : item,
    ),
  };
}

/** Whether Settings' Usage tab can grow to full screen: only the web ledger needs the room. */
export function usageTabExpands(mode: ApiSource): boolean {
  return mode !== "local";
}

/**
 * What the CLI answered when the user used a limit reset; `error` means no
 * clear answer. `unsupported`: the CLI has no reset Skynet can use. Only
 * Codex has one (SKY-1209).
 */
export type CliResetOutcome =
  | "reset"
  | "nothingToReset"
  | "noCredit"
  | "alreadyRedeemed"
  | "unsupported"
  | "error";

/** The message for each reset outcome; each one takes the CLI's name as `cli`. */
export const RESET_RESULT_KEYS: Record<CliResetOutcome, MessageKey> = {
  reset: "localUsage.reset.done",
  alreadyRedeemed: "localUsage.reset.done",
  nothingToReset: "localUsage.reset.nothing",
  noCredit: "localUsage.reset.none",
  unsupported: "localUsage.reset.unsupported",
  error: "localUsage.reset.failed",
};

/**
 * `reconnect`: the CLI sign-in expired or is missing. `unavailable`: the CLI
 * did not answer. `unknown`: the CLI answered in a format Skynet cannot read.
 */
export interface CliQuota {
  status: "ok" | "reconnect" | "unavailable" | "unknown";
  windows: CliQuotaWindow[];
  account?: CliAccount | null;
  models?: CliModelLimit[];
  products?: CliProductShare[];
  credits?: CliCredits | null;
}

export interface CliUsageEntry {
  cli: CliProvider;
  last_used_at: string | null;
  cap: { reset_at: string; message: string } | null;
  windows: Record<CliUsageWindow, CliUsageTotals>;
  quota: CliQuota;
}

/** The read-only report of the CLI calls the user's Skynet runs made. */
export interface CliUsageReport {
  generated_at: string;
  windows: CliUsageWindow[];
  clis: CliUsageEntry[];
}

/** Format a count in the active locale. */
export function formatCount(value: number, locale: string): string {
  return new Intl.NumberFormat(locale).format(value);
}

/** Format a used percent as a whole number in 0 to 100, like the CLIs' own usage views. */
export function formatPercent(value: number, locale: string): string {
  const clamped = Math.max(0, Math.min(100, value));
  return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }).format(clamped / 100);
}

/** Format a reset time as a weekday and time, or `null` when it does not parse. */
export function formatReset(iso: string, locale: string): string | null {
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { weekday: "long", hour: "numeric", minute: "2-digit" }).format(time);
}

/** Format a Codex credit balance as a whole number. */
export function formatCredits(value: number, locale: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 0 }).format(value);
}

/** Format a backend ISO time in the active locale, or `null` when it does not parse. */
export function formatTime(iso: string, locale: string): string | null {
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(time);
}
