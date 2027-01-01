/**
 * The accounts of the local chat engine. Skynet's account list stays the list that the user edits:
 * `syncEngineAccounts` gives it to the engine, which reads each sign-in from the account's own folder.
 */
import { engineCall, EngineError, type EngineStatus, engineStatus } from "@/features/local-engine";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { engineNewsWaits, noteEngineDown, tellEngineRuns } from "@/shared/lib/providers-changed";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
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
// 90 seconds of failed reads in a row, as long as the backend waits for the engine (backend/core/local/t3/engine.py).
const MOST_FAILED_READS = 45;
let polling = false;

// The newest answer. A failed read is no answer, so it stays. Null before the first answer.
type EngineState = EngineStatus["state"];
let known: EngineState | null = null;
let knownFrom = 0;
let reads = 0;
const watchers = new Set<() => void>();

export const engineState = () => known;
export function watchEngineState(tell: () => void): () => void {
  watchers.add(tell);
  return () => void watchers.delete(tell);
}

/** The engine's state, or null when the read fails. A newer read that answered first wins. */
async function readState(): Promise<EngineState | null> {
  const turn = ++reads;
  const answer = (await engineStatus().catch(() => null))?.state ?? null;
  const state = turn < knownFrom ? known : answer;
  if (answer && turn >= knownFrom) {
    knownFrom = turn;
    known = answer;
    for (const tell of watchers) tell();
  }
  // A caller without an answer shows no engine, so the next "ready" must reach it too.
  // A read that failed late counts as well: the backend can be down since the newer answer.
  if (!answer || state !== "ready") noteEngineDown();
  return state;
}

/** Asks again until the state is known. The lists read before that come from Skynet alone and load once more. */
async function pollState(): Promise<void> {
  if (polling) return;
  polling = true;
  try {
    let failed = 0;
    while (failed < MOST_FAILED_READS) {
      // The wait comes first, so reads that fail after each "ready" cannot make a fast loop.
      await new Promise((resolve) => window.setTimeout(resolve, START_POLL_MS));
      const state = await readState();
      if (state === "ready") tellEngineRuns();
      if (state && state !== "starting") return;
      failed = state ? 0 : failed + 1;
    }
    // The next list asks for the state again.
  } finally {
    polling = false;
  }
}

/** The engine's state now; null on the web version and when the read fails. The poll then goes on until it is known. */
export async function readEngineState(): Promise<EngineState | null> {
  if (!isLocalMode()) return null;
  const state = await readState();
  if (!state || state === "starting" || (state === "ready" && engineNewsWaits())) void pollState();
  return state;
}

/** Whether the engine answers now. */
export const engineReady = async (): Promise<boolean> => (await readEngineState()) === "ready";

// The poll stops at an engine that is off or failed. The user can turn it on in another window.
if (typeof window !== "undefined") {
  window.addEventListener("focus", () => {
    if (engineNewsWaits()) void readEngineState();
  });
}

// The last list, for the colors in the model menu.
let lastAccounts: readonly EngineAccountInfo[] = [];

/** The engine's rows of the accounts, or null when it cannot tell. */
export async function engineAccounts(): Promise<readonly EngineAccountInfo[] | null> {
  if (!(await engineReady())) return null;
  try {
    lastAccounts = await engineCall<EngineAccountInfo[]>("providers", "list");
    return lastAccounts;
  } catch (error) {
    // The state can stay "ready" for some seconds after the engine stopped.
    if (error instanceof EngineError && error.code === "disconnected") {
      noteEngineDown();
      void pollState();
    }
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
