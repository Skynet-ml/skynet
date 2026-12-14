/**
 * The coding-agent CLIs the Mac app can run as the proposer's host agent, and
 * the pure helpers of the host CLI field. It lives in `shared/` so pure submit
 * helpers can check a saved CLI without loading the local-runtime feature
 * barrel, which pulls in React hooks.
 */
export type CliProvider = "codex" | "claude" | "antigravity";

export const CLI_PROVIDERS: readonly CliProvider[] = ["codex", "claude", "antigravity"];

export function isCliProvider(value: unknown): value is CliProvider {
  return typeof value === "string" && (CLI_PROVIDERS as readonly string[]).includes(value);
}

// Radix Select cannot hold an empty value, so "no pick" and "off" have their own.
export const HOST_CLI_DEFAULT = "default";
export const HOST_CLI_OFF = "off";

/**
 * The host CLI menu's value. An explicit null is off; no pick, or a saved CLI
 * the app no longer offers, follows the agent engine.
 */
export function hostCliValue(saved: string | null | undefined): string {
  if (isCliProvider(saved)) return saved;
  return saved === null ? HOST_CLI_OFF : HOST_CLI_DEFAULT;
}

/**
 * The proposer patch for a host CLI choice. Picking a CLI keeps the current
 * permission, or starts at workspace only. "off" sends an explicit null, so
 * the backend keeps the sandboxed proposer; any other value sends no pick,
 * and the backend uses its own default CLI.
 */
export function hostCliPatch(
  value: string,
  permission: "workspace_only" | "full_access" | undefined,
): {
  host_cli: CliProvider | null | undefined;
  host_permission: "workspace_only" | "full_access" | undefined;
  host_cli_auto: undefined;
} {
  // Any choice here is the user's, so the patch clears a mark that says the
  // server filled in host_cli; with the mark, the server ignores the pick (SKY-753).
  if (isCliProvider(value)) {
    return {
      host_cli: value,
      host_permission: permission ?? "workspace_only",
      host_cli_auto: undefined,
    };
  }
  return {
    host_cli: value === HOST_CLI_OFF ? null : undefined,
    host_permission: undefined,
    host_cli_auto: undefined,
  };
}

/**
 * The proposer as a run request sends it. An explicit null (off) stays, so the
 * backend does not fill in the agent engine's CLI. A restored draft or a clone
 * may name a host CLI the app no longer offers; the menu shows that as the
 * engine default, so the request drops it and its permission too.
 */
export function withSupportedHostCli<
  T extends { host_cli?: string | null; host_permission?: string | null },
>(proposer: T): T {
  if (isCliProvider(proposer.host_cli)) return proposer;
  if (!("host_cli" in proposer) && !("host_permission" in proposer)) return proposer;
  const { host_cli: hostCli, host_permission: _hostPermission, ...rest } = proposer;
  return (hostCli === null ? { ...rest, host_cli: null } : rest) as T;
}

/** A CLI whose subscription a Mac app run can use in its boxes (SKY-1217, SKY-1218). */
export type SubscriptionCli = "antigravity" | "claude" | "codex";

/** Every CLI subscription a run can use; the backend's `subscription_cli` values. */
export const SUBSCRIPTION_CLIS: readonly SubscriptionCli[] = ["antigravity", "claude", "codex"];

// Radix Select needs one string per item, so a subscription item in the host
// CLI menu carries this prefix.
const SUBSCRIPTION_PICK_PREFIX = "subscription:";

/** The host CLI menu value of a subscription item. */
export function subscriptionPick(cli: SubscriptionCli): string {
  return `${SUBSCRIPTION_PICK_PREFIX}${cli}`;
}

/** The subscription a host CLI menu value or a model name names, or null for none. */
export function subscriptionFromPick(value: string | null | undefined): SubscriptionCli | null {
  const cli = value?.startsWith(SUBSCRIPTION_PICK_PREFIX)
    ? value.slice(SUBSCRIPTION_PICK_PREFIX.length)
    : null;
  return SUBSCRIPTION_CLIS.find((known) => known === cli) ?? null;
}
