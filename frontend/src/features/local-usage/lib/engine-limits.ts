/** Adds the plan limits that the local chat engine knows, for the CLIs whose limits Skynet's own readers do not have. */
import type { CliCredits, CliResetKind, CliUsageEntry, CliUsageReport, ProviderUsageEntry } from "./cli-usage";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { updateId } from "./cli-update.ts";

export interface EngineLimit {
  readonly account: string;
  readonly kind: "session" | "weekly" | "monthly" | "other";
  readonly label: string;
  readonly modelIds: readonly string[] | null;
  readonly usedPercent: number | null;
  readonly resetsAt: string | null;
}

/** What the engine knows of an account's plan use besides its limits. */
export interface EngineUsageAccount {
  readonly account: string;
  readonly access: "allowed" | "denied" | "ask";
  readonly resetCredits: number;
  readonly creditExpiresAt: string | null;
  readonly resetOptions: ReadonlyArray<{
    readonly creditId: string;
    readonly label: string;
    readonly count: number;
    readonly expiresAt: string | null;
  }>;
}

type AccountId = (provider: string, account?: string | null) => string;
type Limits = Pick<CliUsageEntry["quota"], "windows"> & { models: NonNullable<CliUsageEntry["quota"]["models"]> };

const WINDOWS = { session: "5h", weekly: "7d", monthly: "month" } as const;

function limitsOf(limits: readonly EngineLimit[], account: string): Limits | null {
  const known = limits.filter((limit) => limit.account === account && limit.usedPercent !== null);
  if (!known.length) return null;
  const result: Limits = { windows: [], models: [] };
  for (const { kind, label, modelIds, usedPercent, resetsAt } of known) {
    const values = { used_percent: usedPercent!, resets_at: resetsAt };
    if (kind !== "other" && !modelIds) result.windows.push({ window: WINDOWS[kind], ...values });
    // The label names the model, or a window that Skynet has no name for.
    else result.models.push({ name: label, ...values });
  }
  return result;
}

// The engine names a kind of reset only by its label.
const RESET_KINDS: Readonly<Record<string, CliResetKind>> = {
  "5-hour reset": "session",
  "Weekly reset": "weekly",
  "Fable reset": "fable",
  "Full reset": "full",
};

/** The resets that the engine can use for an account, or null to keep the ones that Skynet's own backend uses. */
function creditsOf(
  own: CliCredits | null | undefined,
  account: EngineUsageAccount | undefined,
  provider: string,
): CliCredits | null {
  // Skynet read "none left" itself, and the engine's count can be older.
  if (!account?.resetCredits || own?.resets_available === 0) return null;
  const credits = { resets_available: account.resetCredits, resets_expire_at: account.creditExpiresAt, engine: true } as const;
  if (provider === "codex-cli") return { ...credits, ...own };
  if (provider !== "claude-code") return null;
  const options = account.resetOptions.flatMap(({ creditId, label, count, expiresAt }) =>
    RESET_KINDS[label] ? [{ id: creditId, kind: RESET_KINDS[label], count, expires_at: expiresAt }] : [],
  );
  // Claude takes only a picked reset, so a kind with no name here stays with Skynet's own backend.
  if (!options.length || options.length < account.resetOptions.length) return null;
  if (own?.options?.some(({ id }) => !options.some((option) => option.id === id))) return null;
  return { ...credits, options, ...own };
}

const lacks = (status: string): boolean => status !== "ok" && status !== "loading";

/** Whether a CLI in the report has no numbers. */
export const lacksLimits = (report: CliUsageReport): boolean =>
  [...report.clis, ...report.clis.flatMap((entry) => entry.accounts ?? []), ...(report.providers ?? [])].some(
    ({ quota }) => lacks(quota.status),
  );

/** Fill the missing numbers of `report`, and mark the resets that the engine uses. Skynet's own numbers stay. */
export function withEngineLimits(
  report: CliUsageReport,
  limits: readonly EngineLimit[],
  accountId: AccountId,
  accounts: readonly EngineUsageAccount[] = [],
): CliUsageReport {
  function fill<Q extends { status: string; credits?: CliCredits | null }>(quota: Q, provider: string, account?: string): Q {
    const id = accountId(provider, account);
    const known = accounts.find((each) => each.account === id);
    const found = lacks(quota.status) ? limitsOf(limits, id) : null;
    const filled = found ? { ...quota, status: "ok", ...found } : quota;
    if (filled.status === "ok") {
      const credits = creditsOf(quota.credits, known, provider);
      return credits ? { ...filled, credits } : filled;
    }
    const asks = known?.access === "ask" && (quota.status === "unavailable" || quota.status === "unknown");
    return asks ? { ...quota, status: "needs_access", engine_access: true } : quota;
  }
  return {
    ...report,
    clis: report.clis.map((entry): CliUsageEntry => {
      const provider = updateId(entry.cli);
      return {
        ...entry,
        quota: fill(entry.quota, provider),
        ...(entry.accounts && {
          accounts: entry.accounts.map((each) => ({ ...each, quota: fill(each.quota, provider, each.id) })),
        }),
      };
    }),
    ...(report.providers && {
      providers: report.providers.map(
        (entry): ProviderUsageEntry => ({ ...entry, quota: fill(entry.quota, entry.id) }),
      ),
    }),
  };
}
