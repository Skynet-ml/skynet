"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { CliProvider } from "@/features/billing";
import type {
  CliLoginResult,
  CliLogoutStatus,
  CliUsageReport,
  CliResetOutcome,
  CliUpdateProgress,
  CliUpdateStatus,
} from "../lib/cli-usage";
import { UPDATE_POLL_MS } from "../lib/cli-usage";

// The backend caches each CLI read for 30 s, so a faster poll only reads the cache.
const CLI_USAGE_POLL_MS = 30_000;

// The last report, kept across mounts, so a panel that opens again shows it
// at once while the next read runs.
let lastReport: CliUsageReport | null = null;

async function fetchCliUsage(): Promise<CliUsageReport> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage`, {
    method: "GET",
  });
  if (!res.ok) throw new Error(`local cli usage ${res.status}`);
  return (await res.json()) as CliUsageReport;
}

/** Use one of the user's free limit resets of `cli`. */
export async function postCliReset(cli: CliProvider): Promise<CliResetOutcome> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/reset`, {
    method: "POST",
  });
  if (!res.ok) return "error";
  const body = (await res.json()) as { outcome?: CliResetOutcome };
  return body.outcome ?? "error";
}

/** Start the CLI's own sign-in, which opens the browser. */
export async function postCliLogin(cli: CliProvider): Promise<CliLoginResult> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/login`, {
    method: "POST",
  });
  if (!res.ok) return { status: "error", url: null, seconds_left: null };
  return (await res.json()) as CliLoginResult;
}

/** Sign the CLI out on this computer, so its own terminal session ends too. */
export async function postCliLogout(cli: CliProvider): Promise<CliLogoutStatus> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/logout`, {
    method: "POST",
  });
  if (!res.ok) return "error";
  const body = (await res.json()) as { status?: CliLogoutStatus };
  return body.status ?? "error";
}

const UPDATE_FAILED: CliUpdateProgress = { status: "error", bytes: null, total: null };

async function sendCliUpdate(cli: CliProvider, method: "POST" | "GET"): Promise<CliUpdateProgress> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/update`, { method });
  if (!res.ok) return UPDATE_FAILED;
  const body = (await res.json()) as Partial<CliUpdateProgress>;
  return { status: body.status ?? "error", bytes: body.bytes ?? null, total: body.total ?? null };
}

/**
 * Install the newest version of the CLI with its own updater, and report its
 * download as it runs. The backend runs the update; this polls its progress
 * once a second until it ends.
 */
export async function runCliUpdate(
  cli: CliProvider,
  onProgress: (progress: CliUpdateProgress) => void,
): Promise<CliUpdateStatus> {
  let progress = await sendCliUpdate(cli, "POST");
  while (progress.status === "running") {
    onProgress(progress);
    await new Promise((resolve) => window.setTimeout(resolve, UPDATE_POLL_MS));
    progress = await sendCliUpdate(cli, "GET").catch(() => UPDATE_FAILED);
  }
  return progress.status;
}

/**
 * The local CLI usage report, read again every 30 s while the page is
 * visible, and at once when it becomes visible or the window gets focus. A
 * Mac app window behind another window stays "visible", so focus matters there. Hosted builds never call the
 * route: it exists only in local mode and answers 404 elsewhere. `reload`
 * reads it again at once, for example after a limit reset. `patch` changes
 * the shown report at once, before the next read.
 */
export function useLocalCliUsage(): {
  report: CliUsageReport | null;
  loading: boolean;
  failed: boolean;
  reload: () => void;
  patch: (change: (current: CliUsageReport | null) => CliUsageReport | null) => void;
} {
  const enabled = isLocalMode();
  const [report, setReport] = React.useState<CliUsageReport | null>(lastReport);
  const [loading, setLoading] = React.useState(enabled && lastReport === null);
  const [failed, setFailed] = React.useState(false);
  const request = React.useRef(0);

  const load = React.useCallback(() => {
    if (!enabled) return;
    const id = ++request.current;
    fetchCliUsage()
      .then((next) => {
        if (id !== request.current) return;
        lastReport = next;
        setReport(next);
        setFailed(false);
      })
      .catch(() => {
        if (id === request.current) setFailed(true);
      })
      .finally(() => {
        if (id === request.current) setLoading(false);
      });
  }, [enabled]);

  React.useEffect(() => {
    if (!enabled) return;
    load();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") load();
    }, CLI_USAGE_POLL_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") load();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
      // Drop an answer that arrives after unmount.
      request.current += 1;
    };
  }, [enabled, load]);

  // A local change wins over a read that started before it: that read can hold the old state.
  const patch = React.useCallback(
    (change: (current: CliUsageReport | null) => CliUsageReport | null) => {
      request.current += 1;
      lastReport = change(lastReport);
      setReport(lastReport);
    },
    [],
  );

  return { report, loading, failed, reload: load, patch };
}
