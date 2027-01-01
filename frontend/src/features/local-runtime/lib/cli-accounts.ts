import type { MessageKey } from "@/shared/lib/messages";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { hostCliProvider } from "./local-models.ts";

/** One sign-in of a CLI on this Mac. The first account is the CLI's own. */
export interface CliAccount {
  id: string;
  /** The email of its sign-in; empty while no email is known. `cliAccountName` gives the text to show. */
  name: string;
  default: boolean;
  /** New chats and subagents cannot use it; a chat already on it continues. */
  paused: boolean;
  /** The project of the chat turns it off, so no chat there can use it. */
  off?: boolean;
  /** Its usage limit is reached, so the next account in the order is used until the limit resets. */
  limited?: boolean;
}

/** The accounts of each CLI that can have several, and the account each CLI uses in one chat. */
export interface CliAccounts {
  accounts: Record<string, CliAccount[]>;
  /** Only the CLIs the chat already ran. An id that is not in `accounts` is an account the user removed. */
  chat: Record<string, string>;
  /** The CLIs whose account in this chat is not known, because its record is damaged or gone. */
  chat_unreadable?: string[];
}

/** Fires after a change, so that every open list loads the accounts again. `detail` is the CLI, if known. */
export const ACCOUNTS_CHANGED_EVENT = "skynet:cli-accounts-changed";

/** Fires when a check finds a new email. The lists of accounts load again, but no CLI is asked again. */
export const ACCOUNT_NAMES_CHANGED_EVENT = "skynet:cli-account-names-changed";

const SIGN_INS_KEY = "skynet.cliSignIns";
// Takes over when the window's session storage is blocked or full; a page reload then loses it.
let memory: Record<string, boolean> | null = null;

function knownSignIns(): Record<string, boolean> {
  if (memory) return memory;
  try {
    return JSON.parse(window.sessionStorage.getItem(SIGN_INS_KEY) ?? "{}") as Record<string, boolean>;
  } catch {
    return {};
  }
}

/** Keep the last known state of a sign-in, over a page reload too; undefined forgets it. */
function keepSignIn(login: string, usable: boolean | undefined): void {
  const known = { ...knownSignIns(), [login]: usable } as Record<string, boolean>;
  if (!memory) {
    try {
      window.sessionStorage.setItem(SIGN_INS_KEY, JSON.stringify(known));
      return;
    } catch {
      // The old stored state would look like a change at each read.
    }
  }
  memory = known;
}

// The Usage tab names the CLIs in its own way.
const LOGIN_PROVIDERS: Readonly<Record<string, string>> = {
  claude: "claude-code",
  codex: "codex-cli",
  droid: "acp:factory-droid",
};

type EngineUpdate = (provider?: string, account?: string | null) => Promise<boolean>;
let updateEngine: EngineUpdate | null = null;

/** Set by engine-accounts.ts. An import of that file here makes a circle, and this file loads without the app in tests. */
export function onEngineUpdate(update: EngineUpdate): void {
  updateEngine = update;
}

/**
 * Tell every open list about a change that the app made, and keep the state it left `login` in.
 * The event's detail is the CLI that changed, so that the model list asks only that one.
 */
export function tellAccountsChanged(login?: string, usable?: boolean, provider = login?.split("@")[0]): void {
  if (login) keepSignIn(login, usable);
  const detail = provider && Object.hasOwn(LOGIN_PROVIDERS, provider) ? LOGIN_PROVIDERS[provider] : provider;
  const tell = () => window.dispatchEvent(new CustomEvent(ACCOUNTS_CHANGED_EVENT, { detail }));
  tell();
  // The model list also comes from the engine, which reads the change after this.
  void updateEngine?.(detail, login && (login.split("@")[1] ?? null)).then((updated) => {
    if (updated) tell();
  });
}

/**
 * Take the answer of a sign-in check. The two functions that read a sign-in, `getLoginFolder` and
 * `cliAccountStatus`, call it themselves, so a change that no open screen saw, such as a sign-in
 * that ended during a page reload, still reaches every open list, once.
 * The first answer about a sign-in only learns its state.
 */
export function noteSignIn(login: string, usable: boolean): void {
  const before = knownSignIns()[login];
  if (before === usable) return;
  if (before === undefined) keepSignIn(login, usable);
  else tellAccountsChanged(login, usable);
}

/** The id of the account that uses the CLI's own folder. */
export const FIRST_ACCOUNT = "first";

/** The CLIs that can have several accounts. */
export const ACCOUNT_CLIS = [
  "claude-code",
  "codex-cli",
  "pi",
  "opencode",
  "fx",
  "antigravity",
  "acp:factory-droid",
] as const;

/** A pick that says "not known": nothing goes out on it until the user chooses an account. */
export const ASK_ACCOUNT = "";

/** The account the user picked in a chat for the CLI that runs `model`; none for any other model. */
export function pickedCliAccount(picks: Record<string, string>, model: string | null | undefined): string | undefined {
  const provider = hostCliProvider(model);
  return provider ? picks[provider] : undefined;
}

/** What the model menu says about the accounts of the CLI that runs. */
export interface ChatAccount {
  /** The account the next message uses, or null when the user removed it or it is not known. */
  current: CliAccount | null;
  /** The chat's account is not known, so the user must choose one. */
  unreadable: boolean;
  /** The accounts to choose from. A paused one is open only to the chat that already uses it. */
  rows: Array<CliAccount & { disabled: boolean }>;
  /** The next message leaves the chat's CLI session for another account. */
  switches: boolean;
}

/**
 * The account a chat's next message uses, by the backend's own order: the pick, the account
 * the chat already uses, then the default. Null when there is nothing to choose: the CLI has
 * one account and the chat did not lose another one.
 */
export function chatAccount(data: CliAccounts | null, provider: string | null, pick?: string): ChatAccount | null {
  const rows = provider ? data?.accounts[provider] : undefined;
  if (!provider || !rows?.length) return null;
  const present = data?.chat[provider];
  const unreadable =
    pick === ASK_ACCOUNT || (pick === undefined && Boolean(data?.chat_unreadable?.includes(provider)));
  const wanted = unreadable ? undefined : (pick ?? present ?? rows.find((row) => row.default)?.id);
  const current = rows.find((row) => row.id === wanted) ?? null;
  if (rows.length < 2 && current) return null;
  return {
    current,
    unreadable,
    rows: rows.map((row) => ({ ...row, disabled: Boolean(row.off) || (row.paused && row.id !== present) })),
    switches: Boolean(current && present && present !== current.id),
  };
}

/**
 * The account of the CLI that runs the next message on `model`: the first one for a model with no
 * choice of accounts. Null when it is not known.
 */
export function turnAccount(
  data: CliAccounts | null,
  model: string | null | undefined,
  picks: Readonly<Record<string, string>>,
): string | null {
  const provider = ACCOUNT_CLIS.find((cli) => cli === hostCliProvider(model));
  if (!provider) return FIRST_ACCOUNT;
  if (!data) return null;
  const account = chatAccount(data, provider, picks[provider]);
  return account ? (account.current?.id ?? null) : FIRST_ACCOUNT;
}

/**
 * The Claude Code account whose skills the next message on `model` loads. Any other model loads the
 * first account's. Null when no account is known, so the message loads none.
 */
export function skillsAccount(
  data: CliAccounts | null,
  model: string | null | undefined,
  picks: Readonly<Record<string, string>>,
): string | null {
  return hostCliProvider(model) === "claude-code" ? turnAccount(data, model, picks) : FIRST_ACCOUNT;
}

/**
 * The accounts whose models and sign-in the model list shows, as the list's query. A CLI that
 * is not named uses its default account. A CLI is named only when there is a choice, so most
 * chats share one list. `folder` is the chat's folder on this Mac: OpenCode also has models of a project.
 */
export function listAccountsOf(
  data: CliAccounts | null,
  picks: Readonly<Record<string, string>>,
  folder?: string | null,
): string {
  const query = new URLSearchParams();
  const codex = picks["codex-cli"] || data?.chat["codex-cli"];
  if (codex && (!data || (data.accounts["codex-cli"]?.length ?? 0) > 1)) query.set("codex_account", codex);
  for (const [cli, param] of [
    ["claude-code", "claude_account"],
    ["pi", "pi_account"],
    ["opencode", "opencode_account"],
    ["fx", "fx_account"],
    ["antigravity", "antigravity_account"],
    ["acp:factory-droid", "droid_account"],
  ] as const) {
    const account = picks[cli] || data?.chat[cli];
    if (account && (data?.accounts[cli]?.length ?? 0) > 1) query.set(param, account);
  }
  if (folder) query.set("folder", folder);
  return query.toString();
}

/**
 * The accounts a chat takes along when its messages move to a new chat, which has no record
 * of its own. `data` is null when the accounts of `chat` did not load.
 */
export function carriedAccounts(
  data: CliAccounts | null,
  picks: Readonly<Record<string, string>>,
  chat: string | null,
): Record<string, string> {
  // A chat that was never saved has only its picks.
  if (chat === null) return { ...picks };
  return Object.fromEntries(
    ACCOUNT_CLIS.flatMap((provider) => {
      const known = data && !data.chat_unreadable?.includes(provider) ? data.chat[provider] : ASK_ACCOUNT;
      const account = picks[provider] ?? known;
      return account === undefined ? [] : [[provider, account]];
    }),
  );
}

const ERROR_KEYS: Record<string, MessageKey> = {
  removed: "cli_accounts.error.removed",
  too_many: "cli_accounts.error.too_many",
  not_installed: "cli_accounts.error.not_installed",
  logout_failed: "cli_accounts.error.logout_failed",
  unreadable: "cli_accounts.error.unreadable",
};

/** The message for a refused change, from the backend's reason. */
export function accountErrorKey(reason: string): MessageKey {
  return Object.hasOwn(ERROR_KEYS, reason) ? ERROR_KEYS[reason]! : "cli_accounts.error.failed";
}
