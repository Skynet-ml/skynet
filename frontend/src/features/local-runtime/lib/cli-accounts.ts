import type { MessageKey } from "@/shared/lib/messages";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { hostCliProvider } from "./local-models.ts";

/** One sign-in of a CLI on this Mac. The first account is the CLI's own; its name is empty until renamed. */
export interface CliAccount {
  id: string;
  name: string;
  default: boolean;
  /** New chats and subagents cannot use it; a chat already on it continues. */
  paused: boolean;
}

/** The accounts of each CLI that can have several, and the account each CLI uses in one chat. */
export interface CliAccounts {
  accounts: Record<string, CliAccount[]>;
  /** Only the CLIs the chat already ran. An id that is not in `accounts` is an account the user removed. */
  chat: Record<string, string>;
}

/** Fires after a change, so that every open list loads the accounts again. */
export const ACCOUNTS_CHANGED_EVENT = "skynet:cli-accounts-changed";

/** The id of the account that uses the CLI's own folder. */
export const FIRST_ACCOUNT = "first";

/** The account the user picked in a chat for the CLI that runs `model`; none for any other model. */
export function pickedCliAccount(picks: Record<string, string>, model: string | null | undefined): string | undefined {
  const provider = hostCliProvider(model);
  return provider ? picks[provider] : undefined;
}

/** What the model menu says about the accounts of the CLI that runs. */
export interface ChatAccount {
  /** The account the next message uses, or null when the user removed it. */
  current: CliAccount | null;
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
  const wanted = pick ?? present ?? rows.find((row) => row.default)?.id;
  const current = rows.find((row) => row.id === wanted) ?? null;
  if (rows.length < 2 && current) return null;
  return {
    current,
    rows: rows.map((row) => ({ ...row, disabled: row.paused && row.id !== present })),
    switches: Boolean(current && present && present !== current.id),
  };
}

const ERROR_KEYS: Record<string, MessageKey> = {
  removed: "cli_accounts.error.removed",
  bad_name: "cli_accounts.error.bad_name",
  too_many: "cli_accounts.error.too_many",
  is_default: "cli_accounts.error.is_default",
  not_installed: "cli_accounts.error.not_installed",
  trash_failed: "cli_accounts.error.trash_failed",
  in_use: "cli_accounts.error.in_use",
  logout_failed: "cli_accounts.error.logout_failed",
  unreadable: "cli_accounts.error.unreadable",
};

/** The message for a refused change, from the backend's reason. */
export function accountErrorKey(reason: string): MessageKey {
  return Object.hasOwn(ERROR_KEYS, reason) ? ERROR_KEYS[reason]! : "cli_accounts.error.failed";
}
