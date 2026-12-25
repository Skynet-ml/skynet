import type { CliProvider } from "@/features/billing";
import type { CliLogoutStatus } from "./cli-usage";

/** Why a sign-out did not end signed out: it failed, or a sign-in on this Mac stays. */
export type LogoutFailure = Exclude<CliLogoutStatus, "signed_out">;

// The CLIs with a logout in progress, and the CLIs whose last logout failed. They live outside the
// panel, so a panel that opens again during a logout still shows the sign-out, and learns how it ends.
let runningLogouts: ReadonlySet<CliProvider> = new Set();
let failedLogouts: ReadonlyMap<CliProvider, LogoutFailure> = new Map();
const logoutListeners = new Set<() => void>();

/** Empty the store. Each test starts with an empty store, because the store outlives one mounted panel. */
export function resetLogoutsForTests() {
  runningLogouts = new Set();
  failedLogouts = new Map();
  for (const listener of logoutListeners) listener();
}

function withCli(set: ReadonlySet<CliProvider>, cli: CliProvider, has: boolean) {
  if (set.has(cli) === has) return set;
  const next = new Set(set);
  if (has) next.add(cli);
  else next.delete(cli);
  return next;
}

/** Mark a CLI's logout as running or ended, and tell the subscribers. */
export function setRunningLogout(cli: CliProvider, running: boolean) {
  runningLogouts = withCli(runningLogouts, cli, running);
  logoutListeners.forEach((listener) => listener());
}

/** Keep why a CLI's last logout failed, or null when it did not, and tell the subscribers when that changes. */
export function setFailedLogout(cli: CliProvider, failure: LogoutFailure | null) {
  if ((failedLogouts.get(cli) ?? null) === failure) return;
  const next = new Map(failedLogouts);
  if (failure) next.set(cli, failure);
  else next.delete(cli);
  failedLogouts = next;
  logoutListeners.forEach((listener) => listener());
}

/** Subscribe to store changes, for `useSyncExternalStore`. Returns the unsubscribe function. */
export function subscribeLogouts(listener: () => void) {
  logoutListeners.add(listener);
  return () => logoutListeners.delete(listener);
}

/** Read the CLIs with a logout in progress. */
export const readLogouts = () => runningLogouts;
/** Read the CLIs whose last logout failed, each with the reason. */
export const readFailedLogouts = () => failedLogouts;

