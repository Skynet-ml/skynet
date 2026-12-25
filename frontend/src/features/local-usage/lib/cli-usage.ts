import type { CliProvider } from "@/features/billing";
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

/** A limit window: the run totals use 5h and 7d; a provider's plan can also have a month window. */
export type CliQuotaWindowKey = CliUsageWindow | "month";

export const CLI_QUOTA_WINDOWS: readonly CliQuotaWindowKey[] = ["5h", "7d", "month"];

/** How much of one subscription window the whole account used, as the CLI reports it. */
export interface CliQuotaWindow {
  window: CliQuotaWindowKey;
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
export type CliLogoutStatus = "signed_out" | "mac_signed_in" | "error";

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

/** Whether the panel still polls fast: the read does not show the CLI's usage yet, and the time is not over. */
export function signInPollActive(report: CliUsageReport | null, signIn: CliSignIn, now: number): boolean {
  if (now >= signIn.endsAt) return false;
  return report?.clis.find((item) => item.cli === signIn.cli)?.quota.status !== "ok";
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
 * `loading`: the first read still runs. `refreshing`: a new read runs, so a
 * read again soon gets its answer.
 */
interface CliQuota {
  status: "ok" | "reconnect" | "unavailable" | "unknown" | "loading";
  refreshing?: boolean;
  /** Read from the user's own CLI sign-in: Local chat works with it, and runs need a sign-in in Skynet. */
  host?: boolean;
  windows: CliQuotaWindow[];
  account?: CliAccount | null;
  models?: CliModelLimit[];
  credits?: CliCredits | null;
}

export interface CliUsageEntry {
  cli: CliProvider;
  last_used_at: string | null;
  windows: Record<CliUsageWindow, CliUsageTotals>;
  /** The plan use of the CLI's first account, the CLI's own sign-in on this computer. */
  quota: CliQuota;
  /** The name the user gave to the first account; empty when it has none. */
  account_name?: string;
  /** The plan use of each account the user added. Absent in a report stored before the app read them. */
  accounts?: CliAccountUsage[];
}

/** The plan use of one account the user added to a CLI. */
export interface CliAccountUsage {
  id: string;
  name: string;
  quota: CliQuota;
}

/**
 * The plan use of a provider the user added. `none`: no plan limit to read.
 * `needs_access`: the app reads the provider's stored key only after the user allows it.
 */
export interface ProviderQuota {
  status: "ok" | "none" | "needs_access" | "unavailable";
  windows: CliQuotaWindow[];
  models?: CliModelLimit[];
}

/** A provider the user added, with its plan use; `usage_key` names its rows in the token report. */
export interface ProviderUsageEntry {
  id: string;
  name: string;
  usage_key: string | null;
  needs_access: boolean;
  quota: ProviderQuota;
}

/** The read-only report of the CLI calls the user's Skynet runs made. */
export interface CliUsageReport {
  generated_at: string;
  windows: CliUsageWindow[];
  clis: CliUsageEntry[];
  /** Absent in a report stored before the app listed added providers. */
  providers?: ProviderUsageEntry[];
}

/** The shown quota marked as refreshing while its first backend read still runs, else the new one. */
function keepShown(next: CliQuota, before: CliQuota | undefined): CliQuota {
  return next.status === "loading" && before && before.status !== "loading" ? { ...before, refreshing: true } : next;
}

/** Keep the shown quota of each account whose first backend read still runs, marked as refreshing. */
export function mergeLoadingQuotas(next: CliUsageReport, previous: CliUsageReport | null): CliUsageReport {
  if (!previous) return next;
  return {
    ...next,
    clis: next.clis.map((entry) => {
      const before = previous.clis.find((item) => item.cli === entry.cli);
      return {
        ...entry,
        quota: keepShown(entry.quota, before?.quota),
        ...(entry.accounts && {
          accounts: entry.accounts.map((account) => ({
            ...account,
            quota: keepShown(account.quota, before?.accounts?.find((item) => item.id === account.id)?.quota),
          })),
        }),
      };
    }),
  };
}

/** Whether a backend read of any account still runs, so a read again soon gets its answer. */
export function isRefreshing(report: CliUsageReport | null): boolean {
  return (
    report?.clis.some((entry) => [entry, ...(entry.accounts ?? [])].some((item) => item.quota.refreshing)) ?? false
  );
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
