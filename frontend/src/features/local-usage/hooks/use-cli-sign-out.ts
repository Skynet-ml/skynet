"use client";

import { useCallback, useEffect, useSyncExternalStore } from "react";

import type { CliProvider } from "@/features/billing";
import { tellAccountsChanged } from "@/features/local-runtime";
import { msg } from "@/shared/lib/messages";
import { cliLabel } from "@/shared/ui/cli-logo";
import type { CliLogoutStatus } from "../lib/cli-usage";
import {
  readFailedLogouts,
  readLogouts,
  setFailedLogout,
  setRunningLogout,
  subscribeLogouts,
} from "../lib/logout-store";
import { holdAutoConnect, loadLoginFolders, postCliLogout, SETUP_CLIS } from "./use-local-cli-usage";

// Shown only when the in-app sign-out fails. agy has no sign-out command; its TUI signs out.
const LOGOUT_COMMAND: Record<CliProvider, string | null> = {
  claude: "claude auth logout",
  codex: "codex logout",
  antigravity: null,
};

/** The sign-out of one CLI: whether it runs, why the last one failed, and the call that starts it. */
export function useCliSignOut(cli: CliProvider | null): {
  pending: boolean;
  failure: string | null;
  signOut: () => Promise<void>;
} {
  // A logout outlives this component, so a tab that opens again during it reads the shared store.
  const running = useSyncExternalStore(subscribeLogouts, readLogouts, readLogouts);
  const failed = useSyncExternalStore(subscribeLogouts, readFailedLogouts, readFailedLogouts);
  // The note goes when the user leaves the CLI, so it does not stay forever.
  useEffect(() => {
    if (!cli) return undefined;
    return () => setFailedLogout(cli, null);
  }, [cli]);
  const signOut = useCallback(async () => {
    if (!cli) return;
    // After a sign-out the user picks what to connect, so no other CLI may start on its own.
    SETUP_CLIS.forEach(holdAutoConnect);
    setFailedLogout(cli, null);
    setRunningLogout(cli, true);
    const status = await postCliLogout(cli).catch((): CliLogoutStatus => "error");
    // Read the folder before the logout ends, so the sign-out does not show as undone in between.
    await loadLoginFolders(true, [cli]);
    setFailedLogout(cli, status === "signed_out" ? null : status);
    setRunningLogout(cli, false);
    // Also after a failure, because a failed logout can still have signed the CLI out.
    tellAccountsChanged(cli, status === "signed_out" ? false : undefined);
  }, [cli]);
  let failure: string | null = null;
  if (cli && failed.has(cli)) {
    const command = LOGOUT_COMMAND[cli];
    if (command) failure = msg("localUsage.signOutFailed", { command });
    // The sign-out removed Antigravity's Google login, so only a saved key can still sign it in.
    else if (failed.get(cli) === "mac_signed_in") failure = msg("localUsage.signOutKeyLeft");
    else failure = msg("localUsage.signOutFailedTui", { cli: cliLabel(cli), command: "agy" });
  }
  return { pending: cli !== null && running.has(cli), failure, signOut };
}
