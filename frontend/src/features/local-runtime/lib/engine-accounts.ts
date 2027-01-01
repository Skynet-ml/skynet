/**
 * The accounts of the local chat engine. Skynet's account list stays the list that the user edits:
 * `syncEngineAccounts` gives it to the engine, which reads each sign-in from the account's own folder.
 */
import { engineCall, engineStatus, type EngineStatus } from "@/features/local-engine";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { PROVIDERS_CHANGED_EVENT } from "./add-provider";
import { FIRST_ACCOUNT, onEngineUpdate } from "./cli-accounts";
import { ANTIGRAVITY } from "./local-models";

/** The part of the engine's `AccountInfo` that Skynet uses. */
export interface EngineAccountInfo {
  readonly account: string;
  readonly name: string;
  readonly email: string | null;
  readonly installed: boolean;
  readonly version?: string | null;
  /** The version on the disk. The CLI's own server can still run `version`. */
  readonly installedVersion?: string | null;
  /** Where the CLI keeps the account; `shadowHome` is its own part beside a shared folder. */
  readonly folders?: { readonly home: string; readonly shadowHome: string | null } | null;
  /** What the engine can do for the CLI on this computer. */
  readonly setup?: { readonly canInstall: boolean } | null;
  readonly signIn: "signed_in" | "signed_out" | "unknown";
  /** False: this agent cannot look through a folder before it writes. */
  readonly readsFolder?: boolean;
  /** Whether a chat of it can go back to an earlier message. An edit of a sent message needs this. */
  readonly rollsBack?: boolean;
  /** The user's own color for the account, as `#rrggbb`. */
  readonly color?: string | null;
  /** T3's mark of a CLI, such as "Early Access". */
  readonly mark?: string | null;
  /** Why the installed version of the CLI cannot be used well, and the version to install. */
  readonly incompatible?: { readonly status: "broken" | "unsupported"; readonly recommended: string | null } | null;
  /** Whether the user can give the agent other model servers; null while the engine still asks the agent. */
  readonly takesModelServers?: boolean | null;
  /** A page that the agent asks the user to open before its work goes on. */
  readonly signInAddress?: {
    readonly id: string;
    readonly url: string;
    readonly message: string | null;
    readonly expiresAt: string | null;
  } | null;
  /** Only for Cursor's own account. `sdkMissing`: no chat and no browser sign-in work. */
  readonly cursor?: {
    readonly sdkMissing: boolean;
    readonly usesKey: boolean;
    readonly usageAllowed: boolean;
  } | null;
}

// The same rule as `engine_account` in backend/core/local/t3/accounts.py.
const ENGINE_IDS: Readonly<Record<string, string>> = {
  "claude-code": "claudeAgent",
  "codex-cli": "codex",
  copilot: "githubCopilot",
};
const LONGEST_ID = 64;
const LONGEST_BASE = 31;

/** The engine's id of an account, for example `codex` for the first account of Codex. */
export function engineAccountId(provider: string, account: string | null = FIRST_ACCOUNT): string {
  const base = provider.startsWith("acp:")
    ? `acp-${provider.slice("acp:".length).replace(/[^a-zA-Z0-9_-]/g, "-")}`
    : (ENGINE_IDS[provider] ?? provider);
  return !account || account === FIRST_ACCOUNT
    ? base.slice(0, LONGEST_ID)
    : `${base.slice(0, LONGEST_BASE)}-${account}`;
}

const START_POLL_MS = 2_000;
let awaitingStart = false;
let wasDown = false;

/** Tell the lists and the watches one time when an engine that did not run runs. */
function noteState(state: EngineStatus["state"]): void {
  if (state !== "ready") {
    wasDown = true;
  } else if (wasDown) {
    wasDown = false;
    window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
  }
}

/** The lists read at the app's start come from Skynet alone, so they load once more when the engine is up. */
async function reloadAfterStart(): Promise<void> {
  if (awaitingStart) return;
  awaitingStart = true;
  try {
    let { state } = await engineStatus();
    while (state === "starting") {
      await new Promise((resolve) => setTimeout(resolve, START_POLL_MS));
      state = (await engineStatus()).state;
    }
    noteState(state);
  } catch {
    // The next list asks for the state again.
  } finally {
    awaitingStart = false;
  }
}

/** Whether the engine answers now. */
export async function engineReady(): Promise<boolean> {
  if (!isLocalMode()) return false;
  try {
    const { state } = await engineStatus();
    noteState(state);
    if (state === "starting") void reloadAfterStart();
    return state === "ready";
  } catch {
    return false;
  }
}

// The last list, for the colors in the model menu.
let lastAccounts: readonly EngineAccountInfo[] = [];

/** The engine's rows of the accounts, or null when it cannot tell. */
export async function engineAccounts(): Promise<readonly EngineAccountInfo[] | null> {
  if (!(await engineReady())) return null;
  try {
    lastAccounts = await engineCall<EngineAccountInfo[]>("providers", "list");
    return lastAccounts;
  } catch {
    return null;
  }
}

/** The color of an account in the last list, or null. */
export const accountColor = (provider: string, account: string): string | null =>
  lastAccounts.find((row) => row.account === engineAccountId(provider, account))?.color ?? null;

/** Save the color of an account; null takes it away. Whether it saved. */
export async function saveAccountColor(account: string, color: string | null): Promise<boolean> {
  try {
    await engineCall("providers", "setColor", account, color);
    lastAccounts = lastAccounts.map((row) => (row.account === account ? { ...row, color } : row));
    return true;
  } catch {
    return false;
  }
}

/** Give Skynet's accounts and CLI settings to the engine. Whether it worked. */
export async function syncEngineAccounts(): Promise<boolean> {
  if (!(await engineReady())) return false;
  try {
    const url = `${getRuntimeEnv().apiUrl}/local/host-cli/accounts/engine`;
    return (await fetchWithAuthRetry(url, { method: "POST" })).ok;
  } catch {
    return false;
  }
}

/** The engine's own sign-in of Antigravity, or null. The engine keeps it in a folder that Skynet does not read. */
export async function antigravitySignIn(account: string | null): Promise<boolean | null> {
  const state = (await engineAccounts())?.find((row) => row.account === engineAccountId(ANTIGRAVITY, account))?.signIn;
  return state === "signed_in" ? true : state === "signed_out" ? false : null;
}

/**
 * Sign an account out. `skynet` is Skynet's own sign-out: it works for every CLI, and on the folder that
 * the engine reads too. Only Antigravity has a sign-in of its own in the engine.
 */
export async function signOutEverywhere<T>(
  provider: string,
  account: string | null,
  skynet: () => Promise<T>,
): Promise<T | null> {
  if (provider !== ANTIGRAVITY || (await antigravitySignIn(account)) !== true) return skynet();
  await engineCall("providers", "signOut", engineAccountId(provider, account));
  // Skynet's sign-in can already be gone, and it then refuses.
  return skynet().catch(() => null);
}

/** Tell the engine about a change to the accounts, and to the sign-in of `account`. Whether it knows now. */
export async function updateEngineAccounts(provider?: string, account?: string | null): Promise<boolean> {
  if (!(await syncEngineAccounts())) return false;
  if (!provider || account === undefined) return true;
  return engineCall("providers", "refresh", engineAccountId(provider, account)).then(
    () => true,
    // The engine also reads its accounts from time to time.
    () => false,
  );
}

onEngineUpdate(updateEngineAccounts);
