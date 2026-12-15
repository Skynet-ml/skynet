import type { CliProvider } from "@/features/billing";

// The CLIs with a logout in progress, and the CLIs whose last logout failed. They live outside the
// panel, so a panel that opens again during a logout still shows the sign-out, and learns how it ends.
let runningLogouts: ReadonlySet<CliProvider> = new Set();
let failedLogouts: ReadonlySet<CliProvider> = new Set();
// The CLIs whose last logout in the app signed them out. The Claude token outlives that logout.
let endedLogouts: ReadonlySet<CliProvider> = new Set();
const logoutListeners = new Set<() => void>();

/** Empty the store. Each test starts with an empty store, because the store outlives one mounted panel. */
export function resetLogoutsForTests() {
  runningLogouts = new Set();
  failedLogouts = new Set();
  endedLogouts = new Set();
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

/** Mark a CLI's last logout as failed or not, and tell the subscribers when that changes. */
export function setFailedLogout(cli: CliProvider, failed: boolean) {
  const next = withCli(failedLogouts, cli, failed);
  if (next === failedLogouts) return;
  failedLogouts = next;
  logoutListeners.forEach((listener) => listener());
}

/** Mark a CLI's last logout in the app as signed out or not, and tell the subscribers when that changes. */
export function setEndedLogout(cli: CliProvider, ended: boolean) {
  const next = withCli(endedLogouts, cli, ended);
  if (next === endedLogouts) return;
  endedLogouts = next;
  logoutListeners.forEach((listener) => listener());
}

/** Subscribe to store changes, for `useSyncExternalStore`. Returns the unsubscribe function. */
export function subscribeLogouts(listener: () => void) {
  logoutListeners.add(listener);
  return () => logoutListeners.delete(listener);
}

/** Read the CLIs with a logout in progress. */
export const readLogouts = () => runningLogouts;
/** Read the CLIs whose last logout failed. */
export const readFailedLogouts = () => failedLogouts;
/** Read the CLIs whose last logout in the app signed them out. */
export const readEndedLogouts = () => endedLogouts;
