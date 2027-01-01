"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { CliProvider } from "@/features/billing";
import { engineInLinux, engineInLinuxNow } from "@/features/computer-links/wsl-bridge";
import { engineCall, EngineError } from "@/features/local-engine";
import type { UsageCli } from "@/shared/lib/cli-providers";
import {
  ACCOUNT_NAMES_CHANGED_EVENT,
  ACCOUNTS_CHANGED_EVENT,
  engineAccountId,
  engineReady,
  FIRST_ACCOUNT,
  noteSignIn,
} from "@/features/local-runtime";
import type {
  CliLoginResult,
  CliLogoutStatus,
  CliUsageReport,
  CliResetResult,
} from "../lib/cli-usage";
import { isRefreshing, mergeLoadingQuotas } from "../lib/cli-usage";
import { updateId } from "../lib/cli-update";
import { type EngineLimit, type EngineUsageAccount, lacksLimits, withEngineLimits } from "../lib/engine-limits";

// The backend caches the Claude read for 180 s and each other CLI read for 30 s,
// so a faster poll only reads the cache.
const CLI_USAGE_POLL_MS = 30_000;

// While a CLI read runs in the backend, read again this soon: the answer then comes from its cache.
const CLI_USAGE_REFRESH_MS = 1_000;
const STORED_REPORT_KEY = "skynet.localCliUsage";
const ENGINE_LIMITS_EVENT = "skynet:engine-limits-changed";

// The last report, kept across mounts and app starts, so a panel that opens
// shows it at once while the next read runs.
let lastReport: CliUsageReport | null = null;
const reportListeners = new Set<() => void>();

/** The limits of Windows and of Linux are of different CLIs, so each place has its own report. Null: place not known yet. */
function storedReportKey(): string | null {
  const inLinux = engineInLinuxNow();
  if (inLinux === undefined) return null;
  return inLinux ? `${STORED_REPORT_KEY}.linux` : STORED_REPORT_KEY;
}

function readStoredReport(): CliUsageReport | null {
  try {
    const key = storedReportKey();
    const stored = key && window.localStorage.getItem(key);
    return stored ? (JSON.parse(stored) as CliUsageReport) : null;
  } catch {
    return null;
  }
}

const quotaStarts = new Map<string, number>();

/** When the first read of an account's limits began (`Date.now()`), often before its CLI shows; undefined when unknown. */
export const quotaStartedAt = (cli: UsageCli, account: string) =>
  quotaStarts.get(`${cli}/${account}`);

/** The accounts whose limits the backend reads for the first time. */
function loadingQuotas(report: CliUsageReport | null): string[] {
  return (report?.clis ?? []).flatMap((entry) =>
    [{ id: FIRST_ACCOUNT, quota: entry.quota }, ...(entry.accounts ?? [])]
      .filter((account) => account.quota.status === "loading")
      .map((account) => `${entry.cli}/${account.id}`),
  );
}

function remember(report: CliUsageReport | null): void {
  // A stored report can already say "loading": that read began before this page, so its start stays unknown.
  const before = loadingQuotas(lastReport);
  for (const id of loadingQuotas(report)) {
    if (!before.includes(id)) quotaStarts.set(id, Date.now());
  }
  lastReport = report;
  reportListeners.forEach((listener) => listener());
  const key = storedReportKey();
  if (!key) return;
  try {
    // The account holds the user's email, so it stays in memory only.
    if (report) window.localStorage.setItem(key, JSON.stringify(report, (key, value) => (key === "account" ? undefined : value)));
    else window.localStorage.removeItem(key);
  } catch {
    // A full or blocked storage only loses the fast first paint.
  }
}

async function fetchCliUsage(): Promise<CliUsageReport> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage`, {
    method: "GET",
  });
  if (!res.ok) throw new Error(`local cli usage ${res.status}`);
  const report = (await res.json()) as CliUsageReport;
  const canReset = report.clis.some(({ cli }) => cli === "claude" || cli === "codex");
  if (canReset || lacksLimits(report)) void readEngineLimits();
  return withEngineLimits(report, engineUsage.limits, engineAccountId, engineUsage.accounts);
}

let engineUsage: { limits: readonly EngineLimit[]; accounts: readonly EngineUsageAccount[] } = { limits: [], accounts: [] };

/** Read the engine's limits. The report does not wait for them: a change shows with the read after it. */
async function readEngineLimits(): Promise<void> {
  if (!(await engineReady())) return;
  try {
    const [limits, accounts] = await Promise.all([
      engineCall<EngineLimit[]>("usage", "limits"),
      engineCall<EngineUsageAccount[]>("usage", "accounts"),
    ]);
    if (JSON.stringify({ limits, accounts }) === JSON.stringify(engineUsage)) return;
    engineUsage = { limits, accounts };
    window.dispatchEvent(new Event(ENGINE_LIMITS_EVENT));
  } catch {
    // Without the engine, the report has what Skynet's own readers found.
  }
}

function subscribeReport(listener: () => void): () => void {
  if (isLocalMode()) {
    lastReport ??= readStoredReport();
    if (engineInLinuxNow() === undefined) {
      void engineInLinux().then(() => {
        lastReport ??= readStoredReport();
        reportListeners.forEach((each) => each());
      });
    }
  }
  reportListeners.add(listener);
  return () => reportListeners.delete(listener);
}

/**
 * The last CLI usage report that the app read, or null. It starts no read:
 * a read of Claude's limits runs a real Claude turn, so only the Usage tab
 * starts one.
 */
export function useLastCliUsage(): CliUsageReport | null {
  return React.useSyncExternalStore(
    subscribeReport,
    () => lastReport,
    () => null,
  );
}

const runningResets = new Map<string, Promise<CliResetResult>>();
// The path of a reset that ended with no clear answer. Only that path knows the request, so it alone can ask again
// without a second reset.
const unclearResets = new Map<string, boolean>();

/**
 * Use one of an account's free limit resets; `credit` is the Claude reset that the user picked, and `engine` says that
 * the local chat engine offered it. A reset cannot be undone: while one runs, a second call for the account waits for
 * its answer, and a reset never goes to the other path after an unclear answer.
 */
export function redeemReset(cli: UsageCli, account: string, credit?: string, engine = false): Promise<CliResetResult> {
  const id = `${cli}/${account}`;
  const running = runningResets.get(id);
  if (running) return running;
  const byEngine = unclearResets.get(id) ?? engine;
  const started = (byEngine ? engineReset(cli, account, credit) : postCliReset(cli, account, credit))
    .catch((): CliResetResult => ({ outcome: "error" }))
    .then((result) => {
      if (result.outcome === "error") unclearResets.set(id, byEngine);
      else unclearResets.delete(id);
      return result;
    })
    .finally(() => runningResets.delete(id));
  runningResets.set(id, started);
  return started;
}

async function engineReset(cli: UsageCli, account: string, credit?: string): Promise<CliResetResult> {
  try {
    const { outcome, warning } = await engineCall<{ outcome: CliResetResult["outcome"]; warning: string | null }>(
      "usage",
      "redeemReset",
      engineAccountId(updateId(cli), account),
      credit ?? null,
    );
    await readEngineLimits();
    return outcome === "reset" && warning ? { outcome, reason: "limitsUnconfirmed" } : { outcome };
  } catch (error) {
    // The engine says why only in its text.
    const signedOut = error instanceof EngineError && /^Sign in to /.test(error.message);
    return signedOut ? { outcome: "error", reason: "signedOut" } : { outcome: "error" };
  }
}

/** Let the local chat engine read an account's plan use; true when the engine stored the allow. */
export async function allowEngineUsage(provider: string, account: string): Promise<boolean> {
  try {
    await engineCall("providers", "setUsageAccess", engineAccountId(provider, account), "allowed");
  } catch {
    return false;
  }
  await readEngineLimits();
  return true;
}

async function postCliReset(cli: UsageCli, account: string, credit?: string): Promise<CliResetResult> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/reset`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ account, credit }),
  });
  if (!res.ok) return { outcome: "error" };
  const body = (await res.json()) as Partial<CliResetResult>;
  return { ...body, outcome: body.outcome ?? "error" };
}

/** Let the app read a provider's stored key for its plan use; true when the backend stored the allow. */
export async function postProviderAllow(id: string): Promise<boolean> {
  const res = await fetchWithAuthRetry(
    `${getRuntimeEnv().apiUrl}/local/cli-usage/providers/${encodeURIComponent(id)}/allow`,
    { method: "POST" },
  );
  return res.ok;
}

/** A sign-in answer, with the Codex device code that the login-folder sign-in adds. */
export type FolderLoginResult = CliLoginResult & { user_code?: string | null };

/**
 * Start the CLI's own sign-in, which opens the browser. When the CLI is in its
 * login folder (the Mac app), the answer also has `user_code`: the Codex device
 * code to enter on the vendor's page, else null.
 */
export async function postCliLogin(cli: CliProvider): Promise<FolderLoginResult> {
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

/**
 * The local CLI usage report, read again every 30 s while the page is
 * visible, and at once when it becomes visible, the window gets focus or an account changes. A
 * Mac app window behind another window stays "visible", so focus matters there. Hosted builds never call the
 * route: it exists only in local mode and answers 404 elsewhere. `reload`
 * reads it again at once, for example after a limit reset. The backend answers
 * at once while a CLI read runs, so the hook reads again each second until it ends.
 */
export function useLocalCliUsage(): {
  report: CliUsageReport | null;
  loading: boolean;
  /** A read of this mount answered: until then `report` can be the stored one, from before a sign-in. */
  fresh: boolean;
  failed: boolean;
  reload: () => void;
} {
  const enabled = isLocalMode();
  const [report, setReport] = React.useState<CliUsageReport | null>(lastReport);
  const [loading, setLoading] = React.useState(enabled && lastReport === null);
  const [fresh, setFresh] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const request = React.useRef(0);

  const load = React.useCallback(() => {
    if (!enabled) return;
    const id = ++request.current;
    fetchCliUsage()
      .then((next) => {
        if (id !== request.current) return;
        remember(mergeLoadingQuotas(next, lastReport));
        setReport(lastReport);
        setFresh(true);
        setFailed(false);
      })
      .catch(() => {
        if (id === request.current) setFailed(true);
      })
      .finally(() => {
        if (id === request.current) setLoading(false);
      });
  }, [enabled]);

  // The stored report is read after hydration, before paint, so the server render still matches.
  React.useLayoutEffect(() => {
    if (!enabled || lastReport) return;
    lastReport = readStoredReport();
    if (!lastReport) return;
    setReport(lastReport);
    setLoading(false);
  }, [enabled]);

  const refreshing = isRefreshing(report);
  React.useEffect(() => {
    if (!refreshing) return;
    const timer = window.setTimeout(load, CLI_USAGE_REFRESH_MS);
    return () => window.clearTimeout(timer);
  }, [report, refreshing, load]);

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
    // An added, renamed, removed or signed-in account changes the list of limits.
    window.addEventListener(ACCOUNTS_CHANGED_EVENT, load);
    window.addEventListener(ENGINE_LIMITS_EVENT, load);
    window.addEventListener(ACCOUNT_NAMES_CHANGED_EVENT, load);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
      window.removeEventListener(ACCOUNTS_CHANGED_EVENT, load);
      window.removeEventListener(ENGINE_LIMITS_EVENT, load);
      window.removeEventListener(ACCOUNT_NAMES_CHANGED_EVENT, load);
      // Drop an answer that arrives after unmount.
      request.current += 1;
    };
  }, [enabled, load]);

  return { report, loading, fresh, failed, reload: load };
}

/** What `GET /local/cli-usage/{cli}/login-folder` answers about the CLI in its Mac login folder. */
export type LoginFolderStatus = "not_installed" | "signed_out" | "signed_in" | "signing_in" | "error";

const FOLDER_STATUSES: readonly LoginFolderStatus[] = ["not_installed", "signed_out", "signed_in", "signing_in", "error"];

async function requestStatus(path: string, init: RequestInit = { method: "POST" }): Promise<string> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${path}`, init).catch(() => null);
  if (!res?.ok) return "error";
  const body = (await res.json().catch(() => ({}))) as { status?: unknown };
  return typeof body.status === "string" ? body.status : "error";
}

async function readLoginFolder(cli: CliProvider): Promise<LoginFolderStatus> {
  const status = await requestStatus(`${cli}/login-folder`, { method: "GET" });
  return FOLDER_STATUSES.find((item) => item === status) ?? "error";
}

/**
 * Read whether the CLI is installed in its login folder, and signed in. Every screen reads the
 * folder here, so a changed sign-in reaches every open list.
 */
export async function getLoginFolder(cli: CliProvider): Promise<LoginFolderStatus> {
  const folder = await readLoginFolder(cli);
  // A failed read does not say that the CLI is signed out.
  if (folder !== "error") noteSignIn(cli, folder === "signed_in");
  return folder;
}

/** Install the CLI into its login folder. True when the install worked. */
export async function postCliInstall(cli: CliProvider): Promise<boolean> {
  return (await requestStatus(`${cli}/install`)) === "installed";
}

/** Send the code the vendor's page showed to the running sign-in (Claude Code, Antigravity). True when sent. */
export async function postCliLoginCode(cli: CliProvider, code: string): Promise<boolean> {
  const status = await requestStatus(`${cli}/login/code`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  return status === "sent";
}

/** The CLIs the subscriptions setup offers, in the order it lists them. */
export const SETUP_CLIS: readonly CliProvider[] = ["claude", "codex", "antigravity"];

/** Why a setup failed: the folder check, the install, a sign-in that ended signed out, or one whose time ran out. */
export type SetupError = "check" | "install" | "sign_in" | "timeout";

/**
 * Where one CLI's setup is. `step` is the run the app started: "waiting" in the queue, "checking" the folder, "installing",
 * "signing_in" (with the sign-in page `url`, and Codex's `userCode`), then
 * "done" or "failed" (with the `error`, when known). `folder` is the last
 * login-folder read. `startedAt` is when the step, or the first folder read, began (`Date.now()`):
 * it can be before the view that shows it opened.
 */
export interface CliSetup {
  folder: LoginFolderStatus | null;
  step: "idle" | "waiting" | "checking" | "installing" | "signing_in" | "done" | "failed";
  url: string | null;
  userCode: string | null;
  error: SetupError | null;
  startedAt: number | null;
}

const IDLE: CliSetup = {
  folder: null,
  step: "idle",
  url: null,
  userCode: null,
  error: null,
  startedAt: null,
};

/** The steps of a setup that is queued or runs. */
export const RUNNING_STEPS: ReadonlySet<CliSetup["step"]> = new Set([
  "waiting",
  "checking",
  "installing",
  "signing_in",
]);

// While a sign-in runs, the setup reads the login folder this often.
export const SETUP_POLL_MS = 3_000;
// This many failed login-folder reads in a row end a sign-in wait.
const SETUP_READ_ERRORS = 3;

// The setup state lives outside the components, so the tour card and the
// Settings panel it frames show the same run, and a run outlives a closed panel.
let setups: Readonly<Record<CliProvider, CliSetup>> = { claude: IDLE, codex: IDLE, antigravity: IDLE };
const setupListeners = new Set<() => void>();
let queue: CliProvider[] = [];
let running = false;
// Each step change bumps its CLI's count, so a folder read that started before it is dropped.
const stepChanges: Record<CliProvider, number> = { claude: 0, codex: 0, antigravity: 0 };
const folderReads = new Map<CliProvider, Promise<void>>();
// The CLIs whose running read must read once more after it ends.
const readAgain = new Set<CliProvider>();
let recheck: ReturnType<typeof setTimeout> | null = null;

function setSetup(cli: CliProvider, change: Partial<CliSetup>) {
  if (change.step !== undefined) {
    stepChanges[cli] += 1;
    change = { ...change, startedAt: Date.now() };
    // Only a failed step keeps an error.
    if (change.step !== "failed") change = { ...change, error: null };
  }
  setups = { ...setups, [cli]: { ...setups[cli], ...change } };
  setupListeners.forEach((listener) => listener());
}

/** Empty the store. Each test starts with an empty store, because the store outlives one mounted view. */
export function resetSetupsForTests() {
  cancelled.clear();
  setups = { claude: IDLE, codex: IDLE, antigravity: IDLE };
  queue = [];
  running = false;
  folderReads.clear();
  readAgain.clear();
  if (recheck !== null) clearTimeout(recheck);
  recheck = null;
  setupListeners.forEach((listener) => listener());
}

/** Subscribe to setup changes, for `useSyncExternalStore`. Returns the unsubscribe function. */
export function subscribeSetups(listener: () => void) {
  setupListeners.add(listener);
  return () => setupListeners.delete(listener);
}

/** Read every CLI's setup. */
export const readSetups = () => setups;

/**
 * Read each CLI's login folder again, except a CLI whose setup runs. A "done"
 * or "failed" result that the folder no longer matches (the user signed out
 * or in elsewhere) goes back to "idle", so the row shows the folder state.
 * Each read can start the helper VM, so one CLI never has two reads side by
 * side: a call while its read runs joins it. With `changed`, the caller knows
 * of a change that the running read may have missed, so one more read of that
 * CLI follows it. No CLI waits for the read of another one.
 */
export async function loadLoginFolders(
  changed = false,
  clis: readonly CliProvider[] = SETUP_CLIS,
): Promise<void> {
  await Promise.all(clis.map((cli) => loadFolder(cli, changed)));
}

function loadFolder(cli: CliProvider, changed: boolean): Promise<void> {
  const running = folderReads.get(cli);
  if (running) {
    if (changed) readAgain.add(cli);
    return running;
  }
  const read = async () => {
    try {
      do {
        readAgain.delete(cli);
        await readFolder(cli);
      } while (readAgain.has(cli));
    } finally {
      folderReads.delete(cli);
    }
  };
  const started = read();
  folderReads.set(cli, started);
  return started;
}

async function readFolder(cli: CliProvider): Promise<void> {
  // The backend holds a CLI's lock while it installs or signs in, so a read then would wait minutes.
  if (RUNNING_STEPS.has(setups[cli].step)) return;
  if (setups[cli].folder === null) setSetup(cli, { startedAt: Date.now() });
  const before = stepChanges[cli];
  const folder = await getLoginFolder(cli);
  const { step } = setups[cli];
  if (stepChanges[cli] !== before || RUNNING_STEPS.has(step)) return;
  const stale = (step === "done" && folder !== "signed_in") || (step === "failed" && folder === "signed_in");
  setSetup(cli, stale ? { folder, step: "idle" } : { folder });
  // A sign-in that the usage row started: read again until it ends, so the row never stays "signing in".
  // Only the CLIs still signing in: a read of another CLI can start a helper VM.
  if (folder === "signing_in" && recheck === null) {
    recheck = setTimeout(() => {
      recheck = null;
      void loadLoginFolders(
        true,
        SETUP_CLIS.filter((each) => setups[each].folder === "signing_in"),
      );
    }, SETUP_POLL_MS);
  }
}

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** Install `cli` when its folder has none, start its sign-in, and wait until it is signed in. */
// Sign-ins that the user left; their poll loop stops at its next turn.
const cancelled = new Set<CliProvider>();

/** Stop a CLI's running sign-in, so the user can pick another CLI. The backend's sign-out ends a running sign-in. */
export async function cancelSetup(cli: CliProvider): Promise<void> {
  if (setups[cli].step !== "signing_in") return;
  cancelled.add(cli);
  setSetup(cli, { step: "idle", folder: "signed_out", url: null, userCode: null });
  const status = await postCliLogout(cli).catch(() => null);
  // A folder read during the cancel can have seen the sign-in that this logout ended.
  if (status === "signed_out") noteSignIn(cli, false);
}

async function setUpOne(cli: CliProvider): Promise<void> {
  cancelled.delete(cli);
  setSetup(cli, { step: "checking" });
  let folder = await getLoginFolder(cli);
  setSetup(cli, { folder });
  if (folder === "signed_in") return setSetup(cli, { step: "done" });
  if (folder === "error") return setSetup(cli, { step: "failed", error: "check" });
  if (folder === "not_installed") {
    setSetup(cli, { step: "installing" });
    if (!(await postCliInstall(cli))) return setSetup(cli, { step: "failed", error: "install" });
  }
  setSetup(cli, { step: "signing_in", url: null, userCode: null });
  const login = await postCliLogin(cli).catch(() => null);
  if (cancelled.has(cli)) {
    // The cancel's sign-out can reach the backend before this sign-in started there.
    if (login?.status === "started") await postCliLogout(cli).catch(() => null);
    return;
  }
  if (login?.status !== "started") return setSetup(cli, { step: "failed", error: "sign_in" });
  let started: FolderLoginResult = login;
  setSetup(cli, { url: started.url, userCode: started.user_code ?? null });
  const endsAt = Date.now() + login.seconds_left * 1_000;
  // The backend reads "signing_in" until its sign-in ends; then the folder says whether it worked.
  // The sign-in goes on in the backend, so a few failed reads in a row do not end the wait.
  let errors = 0;
  do {
    await sleep(SETUP_POLL_MS);
    if (cancelled.has(cli)) return;
    folder = await getLoginFolder(cli);
    if (cancelled.has(cli)) return;
    // The backend answers "started" before the CLI prints its URL or Codex code when they come late.
    // While that sign-in still runs, asking again returns it with them; after it ends, asking would start a new one.
    if (folder === "signing_in" && (!started.url || (cli === "codex" && !started.user_code))) {
      const again = await postCliLogin(cli).catch(() => null);
      if (again?.status === "started") {
        started = again;
        setSetup(cli, { url: again.url, userCode: again.user_code ?? null });
      }
    }
    errors = folder === "error" ? errors + 1 : 0;
  } while ((folder === "signing_in" || (folder === "error" && errors < SETUP_READ_ERRORS)) && Date.now() < endsAt);
  if (folder === "signed_in") return setSetup(cli, { folder, step: "done", url: null, userCode: null });
  const error: SetupError = folder === "error" ? "check" : folder === "signing_in" ? "timeout" : "sign_in";
  setSetup(cli, { folder, step: "failed", url: null, userCode: null, error });
}

/**
 * Set up the CLIs one after the other, in the order given. A CLI already in
 * the queue or running is not added twice; a call during a run joins its queue.
 */
export async function setUpClis(clis: readonly CliProvider[]): Promise<void> {
  for (const cli of clis) {
    if (queue.includes(cli) || RUNNING_STEPS.has(setups[cli].step)) continue;
    queue.push(cli);
    setSetup(cli, { step: "waiting" });
  }
  if (running) return;
  running = true;
  try {
    let cli = queue.shift();
    while (cli !== undefined) {
      const current = cli;
      await setUpOne(current).catch(() => setSetup(current, { step: "failed" }));
      cli = queue.shift();
    }
  } finally {
    running = false;
  }
}
