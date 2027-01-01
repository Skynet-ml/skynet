"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";
import {
  ACCOUNT_CLIS,
  ACCOUNT_NAMES_CHANGED_EVENT,
  ACCOUNTS_CHANGED_EVENT,
  ASK_ACCOUNT,
  carriedAccounts,
  chatAccount,
  type ChatAccount,
  type CliAccount,
  type CliAccounts,
  listAccountsOf,
  noteSignIn,
  tellAccountsChanged,
} from "../lib/cli-accounts";
import { engineAccountId, signOutEverywhere } from "../lib/engine-accounts";
import { hostCliProvider } from "../lib/local-models";
import { getLoginStatus } from "./use-host-cli-providers";
import { useProjectRules } from "./use-project-rules";

const BASE = "/local/host-cli/accounts";

/**
 * "Account 2": the place of an account in `rows`, which must hold all accounts of its CLI in the user's
 * order. Account 1 is used first.
 */
export function cliAccountNumber(
  account: { id: string },
  rows: ReadonlyArray<{ id: string }>,
): string {
  return msg("cli_accounts.number", { n: rows.findIndex((row) => row.id === account.id) + 1 });
}

/** What to show for an account outside its settings row: its number, and its email when that is known. */
export function cliAccountName(
  account: { id: string; name: string },
  rows: ReadonlyArray<{ id: string }>,
): string {
  const number = cliAccountNumber(account, rows);
  return account.name ? `${number} (${account.name})` : number;
}

/**
 * What to show for the account of a turn: its number and its current email, else the one that an older
 * version stored. A CLI's only account needs no number next to its email.
 * Null while the accounts are not loaded, or when the turn names no account.
 */
export function turnAccountName(
  data: CliAccounts | null,
  account: {
    provider?: string | null;
    id?: string | null;
    name?: string | null;
    email?: string | null;
  },
): string | null {
  const rows = account.provider ? data?.accounts[account.provider] : undefined;
  const row = rows?.find(({ id }) => id === account.id);
  const known = row?.name || account.email || account.name;
  if (row && rows && (rows.length > 1 || !known))
    return cliAccountName({ id: row.id, name: known || "" }, rows);
  if (known || !rows || !account.id) return known || null;
  return msg("cli_accounts.error.removed");
}

// The last name that the backend gave for each sign-in, in a list or in a sign-in check.
const names: Record<string, string> = {};

/** A refused change; `message` is the backend's reason. */
export class CliAccountError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

/** Call the Mac app's account routes and return the JSON body. */
async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${path}`, {
    ...init,
    headers: init.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (res.ok) return (await res.json()) as T;
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
  throw new CliAccountError(typeof body?.detail === "string" ? body.detail : "failed", res.status);
}

/** The name of an account's sign-in, as the sign-in terminal and the kept states use it. */
export const accountLogin = (provider: string, id: string) => `${provider}@${id}`;

/**
 * Run a change, then tell every open list to load again, also after a change that failed halfway.
 * `signsOut` is the sign-in that the change ends; after a failure its state is not known.
 */
async function change<T>(
  provider: string,
  path: string,
  init: RequestInit,
  signsOut?: string,
): Promise<T> {
  let usable: false | undefined;
  try {
    const body = await call<T>(path, init);
    usable = false;
    return body;
  } finally {
    tellAccountsChanged(signsOut, usable, provider);
  }
}

const accountPath = (provider: string, id: string) =>
  `${BASE}/${encodeURIComponent(provider)}/${encodeURIComponent(id)}`;

/** Add an account; it is not signed in yet. */
export async function addCliAccount(provider: string): Promise<CliAccount> {
  const body = await change<{ account: CliAccount }>(provider, BASE, {
    method: "POST",
    body: JSON.stringify({ provider }),
  });
  return body.account;
}

/** Set the order in which a CLI's accounts are used; `ids` holds every account, the first one used first. */
export async function orderCliAccounts(provider: string, ids: string[]): Promise<void> {
  await change(provider, `${BASE}/${encodeURIComponent(provider)}/order`, {
    method: "PUT",
    body: JSON.stringify({ accounts: ids }),
  });
}

/** Sign an account out through its CLI. */
export async function signOutCliAccount(provider: string, id: string): Promise<void> {
  await signOutEverywhere(provider, id, () =>
    change(provider, `${accountPath(provider, id)}/logout`, { method: "POST" }, accountLogin(provider, id)),
  );
}

/** The state of an account's sign-in (null when its CLI does not say), and its email. */
export async function cliAccountStatus(
  provider: string,
  id: string,
): Promise<{ signed_in: boolean | null; name: string }> {
  const login = accountLogin(provider, id);
  try {
    const status = await call<{ signed_in: boolean | null; name: string }>(
      `${accountPath(provider, id)}/status`,
    );
    // The limit card also offers an account whose CLI does not say.
    noteSignIn(login, status.signed_in !== false);
    // The check can find a new email. The open lists then load again, once.
    const before = names[login];
    names[login] = status.name;
    if (before !== undefined && before !== status.name)
      window.dispatchEvent(new CustomEvent(ACCOUNT_NAMES_CHANGED_EVENT));
    return status;
  } catch (error) {
    // A failed read leaves the sign-in unknown, but the limit card then does not offer the account,
    // so it counts as not usable and the next good answer reaches the card.
    noteSignIn(login, false);
    throw error;
  }
}

/**
 * The sign-in of a CLI that keeps one account. `signOut` says whether Skynet can sign it out.
 * A failed read leaves all of it unknown.
 */
export async function providerSignIn(
  provider: string,
): Promise<{ signedIn: boolean | null; ready: boolean; signOut: boolean }> {
  const status: { signed_in: boolean | null; ready?: boolean | null; sign_out?: boolean } =
    await getLoginStatus(provider).catch(() => ({ signed_in: null }));
  return {
    signedIn: status.signed_in ?? null,
    ready: status.ready === true,
    signOut: status.sign_out === true,
  };
}

/** Sign out a CLI that keeps one account. */
export async function signOutProvider(provider: string): Promise<void> {
  await signOutEverywhere(provider, null, () =>
    change(provider, `/local/host-cli/providers/${encodeURIComponent(provider)}/logout`, { method: "POST" }, provider),
  );
}

/** Load the lists, and keep the names that they show. */
async function callLists(path: string): Promise<CliAccounts> {
  const data = await call<CliAccounts>(path);
  for (const [provider, rows] of Object.entries(data.accounts))
    for (const row of rows) names[accountLogin(provider, row.id)] = row.name;
  return data;
}

/** The accounts, and the ones `chat` uses. A chat that the server lost has a list but no known account. */
export async function loadAccounts(
  chat: string | null,
): Promise<{ data: CliAccounts; lost: boolean }> {
  if (!chat) return { data: await callLists(BASE), lost: false };
  try {
    return { data: await callLists(`${BASE}?chat=${encodeURIComponent(chat)}`), lost: false };
  } catch (error) {
    if (!(error instanceof CliAccountError) || error.status !== 404) throw error;
    const data = await callLists(BASE);
    // With one account there is nothing to mistake.
    const chat_unreadable = Object.keys(data.accounts).filter(
      (cli) => data.accounts[cli]!.length > 1,
    );
    return { data: { ...data, chat_unreadable }, lost: true };
  }
}

/**
 * The accounts of the Mac's CLIs, and the ones a chat uses. Hosted builds load nothing.
 * `turn` is any value that changes when a turn ends: a chat's first turn records its account.
 */
export function useCliAccounts(
  chat: string | null = null,
  turn?: unknown,
): { data: CliAccounts | null; error: boolean; reload: () => void } {
  const local = isLocalMode();
  const [loaded, setLoaded] = React.useState<{ chat: string | null; data: CliAccounts } | null>(
    null,
  );
  const [failed, setFailed] = React.useState<{ chat: string | null } | null>(null);
  const [tries, setTries] = React.useState(0);
  const reload = React.useCallback(() => setTries((n) => n + 1), []);
  React.useEffect(() => {
    if (!local) return;
    const events = [ACCOUNTS_CHANGED_EVENT, ACCOUNT_NAMES_CHANGED_EVENT];
    for (const event of events) window.addEventListener(event, reload);
    return () => {
      for (const event of events) window.removeEventListener(event, reload);
    };
  }, [local, reload]);
  React.useEffect(() => {
    if (!local) return;
    let active = true;
    loadAccounts(chat)
      .then(({ data, lost }) => {
        if (!active) return;
        setFailed(null);
        // What the chat used before the server lost it is still true.
        setLoaded((before) => (lost && before?.chat === chat ? before : { chat, data }));
      })
      .catch(() => {
        if (active) setFailed({ chat });
      });
    return () => {
      active = false;
    };
  }, [local, chat, turn, tries]);
  // Another chat's answer says nothing about this chat's account.
  return {
    data: loaded && loaded.chat === chat ? loaded.data : null,
    error: failed?.chat === chat,
    reload,
  };
}

/** The accounts of a chat that hold for each of its CLIs, whichever model runs. */
export interface ChatCliAccounts {
  data: CliAccounts | null;
  error: boolean;
  reload: () => void;
  /** The accounts of the model list (`listAccountsOf`): empty for the default accounts, null until they load. */
  listAccounts: string | null;
  /** What a new chat with this chat's messages must keep. */
  carried: Record<string, string>;
}

/** Marks the accounts that the project turns off. They show as paused. */
function withProjectAccounts(data: CliAccounts, on: Readonly<Record<string, boolean>>): CliAccounts {
  const accounts = Object.entries(data.accounts).map(([cli, rows]) => [
    cli,
    rows.map((row) => (on[engineAccountId(cli, row.id)] === false ? { ...row, paused: true, off: true } : row)),
  ]);
  return { ...data, accounts: Object.fromEntries(accounts) };
}

/** Load a chat's accounts. `onPick` stores a pick, as the model menu does. */
export function useChatCliAccounts({
  chat,
  picks,
  turn,
  onPick,
  folder,
}: {
  chat: string | null;
  picks: Readonly<Record<string, string>>;
  turn: unknown;
  onPick: (provider: string, account: string) => void;
  /** The chat's folder on this Mac, whose own models the list then has too. */
  folder?: string | null;
}): ChatCliAccounts {
  const local = isLocalMode();
  const { data: read, error, reload } = useCliAccounts(chat, turn);
  const { state: project } = useProjectRules(folder ?? null);
  const data = React.useMemo(() => read && project ? withProjectAccounts(read, project.rules.accounts) : read, [read, project]);
  const carried = React.useMemo(
    () => (local ? carriedAccounts(data, picks, chat) : {}),
    [local, data, picks, chat],
  );
  // A chat can restart before its accounts load. A CLI with one account then leaves nothing to ask.
  React.useEffect(() => {
    for (const cli of ACCOUNT_CLIS) {
      const rows = data?.accounts[cli];
      if (picks[cli] === ASK_ACCOUNT && rows?.length === 1) onPick(cli, rows[0]!.id);
    }
  }, [data, picks, onPick]);
  // Another chat's accounts would show another account's models.
  return { data, error, reload, listAccounts: data && listAccountsOf(data, picks, folder), carried };
}

/** The CLI that runs `model`, and the account a chat's next message uses; no account when there is no choice. */
export function useChatCliAccount({
  accounts,
  model,
  picks,
}: {
  accounts: Pick<ChatCliAccounts, "data" | "error">;
  model: string | null | undefined;
  picks: Readonly<Record<string, string>>;
}): {
  provider: string | null;
  account: ChatAccount | null;
  /** The list of the CLI's accounts did not load. */
  failed: boolean;
} {
  const { data, error } = accounts;
  const provider = hostCliProvider(model);
  const pick = provider ? picks[provider] : undefined;
  const account = React.useMemo(() => chatAccount(data, provider, pick), [data, provider, pick]);
  return {
    provider,
    account,
    failed: error && !data && ACCOUNT_CLIS.some((cli) => cli === provider),
  };
}
