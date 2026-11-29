import type { CliUsageReport } from "@/features/local-usage";
import type { ModelConfig } from "@/shared/types/api";

/** A CLI whose subscription plan a This Mac run can use. */
export type PlanCli = "codex" | "claude";

/** One plan limit a This Mac run uses: the weekly plan, or one model's weekly limit. */
export interface PlanLimit {
  cli: PlanCli;
  /** `weekly`, or `model:<name>` for a limit that covers only some models. */
  limit: "weekly" | `model:${string}`;
}

/** The share of one plan limit the run may use, as an absolute percent of that limit. */
export interface PlanShare extends PlanLimit {
  percent: number;
}

/** What is left of one plan limit, in percent, as the CLI reports it. */
export interface PlanRemainder extends PlanLimit {
  remaining_percent: number;
}

/** A share that asks for more than its limit has left. */
export interface PlanShareOver extends PlanShare {
  remaining: number;
}

export const WEEKLY_LIMIT = "weekly";
export const MODEL_LIMIT_PREFIX = "model:";
export const DEFAULT_PLAN_SHARE_PERCENT = 5;
/** The 422 code the server sends when a share is above its limit's remainder. */
export const PLAN_SHARE_ABOVE_REMAINDER = "budget.plan_share_above_remainder";
/** The 422 code the server sends when the plan reading does not show a share's limit. */
export const PLAN_SHARE_LIMIT_MISSING = "budget.plan_share_limit_missing";

/** Whether a submit error code is the server refusing a plan share. */
export function planShareRefused(code: string | undefined): boolean {
  return code === PLAN_SHARE_ABOVE_REMAINDER || code === PLAN_SHARE_LIMIT_MISSING;
}

const PLAN_CLIS: readonly PlanCli[] = ["codex", "claude"];

/** The model family a quota entry names, for example `opus` for "Opus 4.1". */
function family(name: string): string {
  return name.trim().split(/\s+/)[0]?.toLowerCase() ?? "";
}

/**
 * The plan limits a This Mac run uses. Each CLI whose subscription runs one
 * of the run's models gives its weekly plan. Claude also gives each model
 * limit whose family (the first word of its name) is in a run model's name.
 *
 * Args:
 *   models: The run's models.
 *   report: The CLI usage report, or null while it has not loaded.
 *
 * Returns:
 *   The limits, Codex first, each CLI's weekly limit before its model limits.
 */
export function planLimits(
  models: readonly ModelConfig[],
  report: CliUsageReport | null,
): PlanLimit[] {
  const used = models.filter(
    (model) => model.token_source === "subscription" && model.cli_provider,
  );
  const limits: PlanLimit[] = [];
  for (const cli of PLAN_CLIS) {
    const cliModels = used.filter((model) => model.cli_provider === cli);
    if (cliModels.length === 0) continue;
    limits.push({ cli, limit: WEEKLY_LIMIT });
    if (cli !== "claude") continue;
    const names = cliModels.map((model) => model.name.toLowerCase());
    const entry = report?.clis.find((item) => item.cli === cli);
    for (const quota of entry?.quota.models ?? []) {
      const key = family(quota.name);
      if (key && names.some((name) => name.includes(key))) {
        limits.push({ cli, limit: `${MODEL_LIMIT_PREFIX}${quota.name}` });
      }
    }
  }
  return limits;
}

/**
 * What is left of one plan limit, in whole-number percent from 0 to 100.
 * Null when the CLI reading is not `ok` or does not have that limit.
 */
export function planRemainder(
  report: CliUsageReport | null,
  { cli, limit }: PlanLimit,
): number | null {
  const quota = report?.clis.find((item) => item.cli === cli)?.quota;
  if (!quota || quota.status !== "ok") return null;
  const used =
    limit === WEEKLY_LIMIT
      ? quota.windows.find((item) => item.window === "7d")?.used_percent
      : limit.startsWith(MODEL_LIMIT_PREFIX)
        ? quota.models?.find((item) => item.name === limit.slice(MODEL_LIMIT_PREFIX.length))
            ?.used_percent
        : undefined;
  if (used == null || !Number.isFinite(used)) return null;
  return Math.max(0, Math.min(100, Math.round((100 - used) * 100) / 100));
}

/** The known remainders of `limits`; a limit with no reading is left out. */
export function planRemainders(
  report: CliUsageReport | null,
  limits: readonly PlanLimit[],
): PlanRemainder[] {
  const known: PlanRemainder[] = [];
  for (const item of limits) {
    const remaining = planRemainder(report, item);
    if (remaining != null)
      known.push({ cli: item.cli, limit: item.limit, remaining_percent: remaining });
  }
  return known;
}

/** What is left of one plan limit for the agent; null when the CLI gives no reading. */
export interface PlanReading extends PlanLimit {
  remaining_percent: number | null;
}

/**
 * Every plan limit a share may name, for the agent: each limit the run uses,
 * then each limit a held share names (see `syncPlanShares`), with its
 * remainder or null. The server refuses a share for a limit not in the list.
 */
export function planReadings(
  limits: readonly PlanLimit[],
  shares: readonly PlanShare[],
  remainders: readonly PlanRemainder[],
): PlanReading[] {
  const all: PlanLimit[] = [...limits];
  for (const share of shares) if (!all.some((item) => sameLimit(item, share))) all.push(share);
  return all.map((item) => ({
    cli: item.cli,
    limit: item.limit,
    remaining_percent:
      remainders.find((known) => sameLimit(known, item))?.remaining_percent ?? null,
  }));
}

function sameLimit(a: PlanLimit, b: PlanLimit): boolean {
  return a.cli === b.cli && a.limit === b.limit;
}

/**
 * Keep the shares in step with the limits the run uses: add a new limit at
 * the default share, keep the user's share for a limit still in use, and drop
 * the rest. A CLI's model limits are known only while its quota reading is
 * `ok`. Until then (no report yet, or a reading that failed), a saved
 * model-limit share of a CLI still in use stays, so a reload or a failed
 * reading does not lose it.
 *
 * Args:
 *   shares: The user's current shares.
 *   limits: The limits the run uses (see `planLimits`).
 *   report: The CLI usage report, or null while it has not loaded.
 *
 * Returns:
 *   `shares` itself when nothing changes, else the new list in `limits` order.
 */
export function syncPlanShares(
  shares: readonly PlanShare[],
  limits: readonly PlanLimit[],
  report: CliUsageReport | null,
): readonly PlanShare[] {
  const next: PlanShare[] = limits.map(
    (item) =>
      shares.find((share) => sameLimit(share, item)) ?? {
        ...item,
        percent: DEFAULT_PLAN_SHARE_PERCENT,
      },
  );
  for (const share of shares) {
    const modelLimitsKnown =
      report?.clis.find((item) => item.cli === share.cli)?.quota.status === "ok";
    const kept =
      !modelLimitsKnown &&
      share.limit.startsWith(MODEL_LIMIT_PREFIX) &&
      limits.some((item) => item.cli === share.cli) &&
      !next.some((item) => sameLimit(item, share));
    if (kept) next.push(share);
  }
  const same =
    next.length === shares.length && next.every((share, index) => share === shares[index]);
  return same ? shares : next;
}

/** The first share above its limit's known remainder, or null when none is. */
export function planShareOver(
  shares: readonly PlanShare[],
  remainders: readonly PlanRemainder[],
): PlanShareOver | null {
  for (const share of shares) {
    const known = remainders.find((item) => sameLimit(item, share));
    if (known && share.percent > known.remaining_percent)
      return { ...share, remaining: known.remaining_percent };
  }
  return null;
}

/**
 * Whether `value` is one well-formed share, by the server's rule
 * (`BlackboxPlanShare`): `cli` is codex or claude, `limit` is `weekly` or
 * `model:<name>` (200 characters at most), and `percent` is a finite number
 * above 0 and at most 100. `parsePlanShares` in the agent panel uses the
 * same rule.
 */
export function isPlanShare(value: unknown): value is PlanShare {
  if (!value || typeof value !== "object") return false;
  const { cli, limit, percent } = value as Record<string, unknown>;
  return (
    (cli === "codex" || cli === "claude") &&
    typeof limit === "string" &&
    limit.length <= 200 &&
    (limit === WEEKLY_LIMIT || /^model:[^\n]+$/.test(limit)) &&
    typeof percent === "number" &&
    Number.isFinite(percent) &&
    percent > 0 &&
    percent <= 100
  );
}

/**
 * Read a share list from an untrusted source (a cloned run, a shared draft).
 * Keeps the well-formed entries (see `isPlanShare`) with their percent as
 * given, and keeps the first entry of each limit.
 *
 * Returns:
 *   The shares, or null when `value` is not a list.
 */
export function normalizePlanShares(value: unknown): PlanShare[] | null {
  if (!Array.isArray(value)) return null;
  const shares: PlanShare[] = [];
  for (const item of value) {
    if (!isPlanShare(item)) continue;
    const share: PlanShare = { cli: item.cli, limit: item.limit, percent: item.percent };
    if (!shares.some((known) => sameLimit(known, share))) shares.push(share);
  }
  return shares;
}

/**
 * The run request's `plan_shares`: the list for a This Mac run with a limit,
 * null for a run with no limit and for a Remote run.
 */
export function planSharesRequest(
  planBudget: boolean,
  uncapped: boolean,
  shares: readonly PlanShare[],
): PlanShare[] | null {
  if (!planBudget || uncapped) return null;
  return shares.map(({ cli, limit, percent }) => ({ cli, limit, percent }));
}
