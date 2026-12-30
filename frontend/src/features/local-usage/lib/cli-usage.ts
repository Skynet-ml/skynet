import type { UsageCli } from "@/shared/lib/cli-providers";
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

/** What a Claude limit reset refills. */
export type CliResetKind = "session" | "weekly" | "fable" | "full";

/** One kind of Claude limit reset that the account can use now; `id` is the one to use first. */
export interface CliResetOption {
  id: string;
  kind: CliResetKind;
  count: number;
  expires_at: string | null;
}

/** The limit resets the account can use. Each field is null when the CLI does not send it. */
export interface CliCredits {
  resets_available: number | null;
  resets_expire_at: string | null;
  /** Only Claude has kinds of resets, so the user picks one. */
  options?: CliResetOption[];
  /** The local chat engine uses these resets; absent when Skynet's own backend does. */
  engine?: true;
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

/**
 * What the CLI answered when the user used a limit reset; `error` means no
 * clear answer. `unsupported`: the CLI has no reset Skynet can use. Only
 * Claude and Codex have one.
 */
export type CliResetOutcome =
  | "reset"
  | "nothingToReset"
  | "noCredit"
  | "alreadyRedeemed"
  | "unsupported"
  | "error";

/** Why Claude did not confirm a reset, or its new limits after one. */
export type CliResetReason =
  | "malformedCredit"
  | "loginUnreadable"
  | "accountUnreadable"
  | "signedOut"
  | "rateLimited"
  | "coolingDown"
  | "unconfirmed"
  | "requestFailed"
  | "limitsUnconfirmed";

/** What `POST /local/cli-usage/{cli}/reset` answers. */
export interface CliResetResult {
  outcome: CliResetOutcome;
  reason?: CliResetReason;
}

/** The message for each reason; it shows in place of the outcome's message. */
export const RESET_REASON_KEYS: Record<CliResetReason, MessageKey> = {
  malformedCredit: "localUsage.reset.malformed",
  loginUnreadable: "localUsage.reset.loginUnreadable",
  accountUnreadable: "localUsage.reset.accountUnreadable",
  signedOut: "localUsage.reset.signedOut",
  rateLimited: "localUsage.reset.rateLimited",
  coolingDown: "localUsage.reset.coolingDown",
  unconfirmed: "localUsage.reset.failed",
  requestFailed: "localUsage.reset.requestFailed",
  limitsUnconfirmed: "localUsage.reset.limitsUnconfirmed",
};

/** The name of each kind of reset, and what it refills. */
export const RESET_KIND_KEYS: Record<CliResetKind, { label: MessageKey; note: MessageKey }> = {
  session: { label: "localUsage.reset.session", note: "localUsage.reset.sessionNote" },
  weekly: { label: "localUsage.reset.weekly", note: "localUsage.reset.weeklyNote" },
  fable: { label: "localUsage.reset.fable", note: "localUsage.reset.fableNote" },
  full: { label: "localUsage.reset.full", note: "localUsage.reset.fullNote" },
};

/** The message for each reset outcome; each one takes the CLI's name as `cli`. */
export const RESET_RESULT_KEYS: Record<CliResetOutcome, MessageKey> = {
  reset: "localUsage.reset.done",
  alreadyRedeemed: "localUsage.reset.already",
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
  /** `needs_access`: the local chat engine reads this CLI's plan use only after the user allows it. */
  status: "ok" | "needs_access" | "reconnect" | "unavailable" | "unknown" | "loading";
  engine_access?: true;
  refreshing?: boolean;
  /** Read from the user's own CLI sign-in: Local chat works with it, and runs need a sign-in in Skynet. */
  host?: boolean;
  windows: CliQuotaWindow[];
  account?: CliAccount | null;
  models?: CliModelLimit[];
  credits?: CliCredits | null;
}

export interface CliUsageEntry {
  cli: UsageCli;
  last_used_at: string | null;
  windows: Record<CliUsageWindow, CliUsageTotals>;
  /** The plan use of the CLI's first account, the CLI's own sign-in on this computer. */
  quota: CliQuota;
  /** The email of the first account; empty when it is not known. */
  account_name?: string;
  /** The plan use of each account the user added. Absent in a report stored before the app read them. */
  accounts?: CliAccountUsage[];
  /** The id of every account in the user's order, the CLI's own account included. */
  order?: string[];
}

/** The plan use of one account the user added to a CLI. */
export interface CliAccountUsage {
  id: string;
  /** The email of its sign-in; empty when it is not known. */
  name: string;
  quota: CliQuota;
}

/** What is left on an account with no known limit; `as_of` is set when the CLI learned it earlier. */
export interface ProviderBalance {
  amount: number;
  unit: "usd" | "credits";
  as_of: string | null;
}

/**
 * The plan use of a provider the user added. `none`: no plan limit to read.
 * `needs_access`: the app reads the provider's stored key only after the user allows it.
 * `reconnect`: the CLI is signed out.
 * `partial`: why a part of the plan use is missing next to the numbers of an `ok` quota.
 */
export interface ProviderQuota {
  status: "ok" | "none" | "needs_access" | "reconnect" | "unavailable";
  /** The user's allow goes to the local chat engine, because Skynet's own reader has nothing to ask for. */
  engine_access?: true;
  windows: CliQuotaWindow[];
  models?: CliModelLimit[];
  balance?: ProviderBalance;
  partial?: "needs_access" | "reconnect" | "unavailable";
}

/** A provider the user added, with its plan use; `usage_key` names its rows in the token report. */
export interface ProviderUsageEntry {
  id: string;
  name: string;
  usage_key: string | null;
  /** Every account of the CLI in the user's order; empty when it can have only one. */
  accounts?: Array<Pick<CliAccountUsage, "id" | "name">>;
  needs_access: boolean;
  /** The CLI renews the sign-in that the app reads when the user opens it. Absent in a report stored before the app sent it. */
  renews_sign_in?: boolean;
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

/** Format a balance: US dollars as money, credits as a number. */
export function formatBalance({ amount, unit }: ProviderBalance, locale: string): string {
  return new Intl.NumberFormat(
    locale,
    unit === "usd" ? { style: "currency", currency: "USD" } : { maximumFractionDigits: 2 },
  ).format(amount);
}

/** Format a reset time as a weekday and time, or `null` when it does not parse. */
export function formatReset(iso: string, locale: string): string | null {
  const time = new Date(iso);
  if (Number.isNaN(time.getTime())) return null;
  return new Intl.DateTimeFormat(locale, { weekday: "long", hour: "numeric", minute: "2-digit" }).format(time);
}

/** Format the time left until `iso` in its two largest units, at least one minute, or `null` when it does not parse. */
export function formatTimeLeft(iso: string, locale: string, now = Date.now()): string | null {
  const minutes = Math.max(1, Math.ceil((Date.parse(iso) - now) / 60_000));
  if (Number.isNaN(minutes)) return null;
  const days = Math.floor(minutes / 1440);
  const hours = Math.floor((minutes % 1440) / 60);
  const parts: Array<[number, string]> = days
    ? [[days, "day"], [hours, "hour"]]
    : hours
      ? [[hours, "hour"], [minutes % 60, "minute"]]
      : [[minutes, "minute"]];
  return parts
    .map(([value, unit]) => new Intl.NumberFormat(locale, { style: "unit", unit, unitDisplay: "short" }).format(value))
    .join(" ");
}
