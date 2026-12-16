/**
 * The coding-agent CLIs the Mac app knows, and the pure helpers of the
 * proposer's subscription field. It lives in `shared/` so pure submit helpers
 * can read a pick without loading the local-runtime feature barrel, which
 * pulls in React hooks.
 */
export type CliProvider = "codex" | "claude" | "antigravity";

export const CLI_PROVIDERS: readonly CliProvider[] = ["codex", "claude", "antigravity"];

export function isCliProvider(value: unknown): value is CliProvider {
  return typeof value === "string" && (CLI_PROVIDERS as readonly string[]).includes(value);
}

/** A CLI whose subscription a Mac app run can use in its boxes (SKY-1217, SKY-1218). */
export type SubscriptionCli = "antigravity" | "claude" | "codex";

/** Every CLI subscription a run can use; the backend's `subscription_cli` values. */
export const SUBSCRIPTION_CLIS: readonly SubscriptionCli[] = ["antigravity", "claude", "codex"];

/**
 * The most proposer sessions a run opens at once on each CLI subscription
 * (SKY-1248). The server refuses a higher `max_parallel_proposals`; keep these
 * in step with `SUBSCRIPTION_MAX_PARALLEL_SESSIONS` in backend/core/models/blackbox.py.
 */
export const SUBSCRIPTION_MAX_PARALLEL_SESSIONS: Readonly<Record<SubscriptionCli, number>> = {
  antigravity: 2,
  claude: 2,
  codex: 1,
};

// Radix Select needs one string per item, so a subscription item in the
// subscription menu carries this prefix.
const SUBSCRIPTION_PICK_PREFIX = "subscription:";

// Radix Select cannot hold an empty value, so "no subscription" has its own.
export const SUBSCRIPTION_OFF = "off";

/** The subscription menu value of a subscription item. */
export function subscriptionPick(cli: SubscriptionCli): string {
  return `${SUBSCRIPTION_PICK_PREFIX}${cli}`;
}

/** The subscription a subscription menu value or a model name names, or null for none. */
export function subscriptionFromPick(value: string | null | undefined): SubscriptionCli | null {
  const cli = value?.startsWith(SUBSCRIPTION_PICK_PREFIX)
    ? value.slice(SUBSCRIPTION_PICK_PREFIX.length)
    : null;
  return SUBSCRIPTION_CLIS.find((known) => known === cli) ?? null;
}
