/** Adds the plan limits that the local chat engine knows, for the CLIs whose limits Skynet's own readers do not have. */
import type { CliUsageEntry, CliUsageReport, ProviderUsageEntry } from "./cli-usage";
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

const lacks = (status: string): boolean => status !== "ok" && status !== "loading";

/** Whether a CLI in the report has no numbers. */
export const lacksLimits = (report: CliUsageReport): boolean =>
  [...report.clis, ...report.clis.flatMap((entry) => entry.accounts ?? []), ...(report.providers ?? [])].some(
    ({ quota }) => lacks(quota.status),
  );

/** Fill the missing numbers of `report`. Skynet's own numbers stay, because they also have the reset credits. */
export function withEngineLimits(
  report: CliUsageReport,
  limits: readonly EngineLimit[],
  accountId: AccountId,
): CliUsageReport {
  function fill<Q extends { status: string }>(quota: Q, provider: string, account?: string): Q {
    const found = lacks(quota.status) ? limitsOf(limits, accountId(provider, account)) : null;
    return found ? { ...quota, status: "ok", ...found } : quota;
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
