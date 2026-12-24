"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";
import {
  ACCOUNT_CLIS,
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
import { hostCliProvider } from "../lib/local-models";

const BASE = "/local/host-cli/accounts";

/** An account's name; the first account has none until the user names it. */
export const cliAccountName = (account: { name: string }) => account.name || msg("cli_accounts.this_mac");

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
async function change<T>(provider: string, path: string, init: RequestInit, signsOut?: string): Promise<T> {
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
export async function addCliAccount(provider: string, name: string): Promise<CliAccount> {
  const body = await change<{ account: CliAccount }>(provider, BASE, {
    method: "POST",
    body: JSON.stringify({ provider, name }),
  });
  return body.account;
}

/** Rename, pause or resume an account, or make it the default for new chats. */
export async function updateCliAccount(
  provider: string,
  id: string,
  patch: { name?: string; default?: true; paused?: boolean },
): Promise<void> {
  await change(provider, accountPath(provider, id), { method: "PATCH", body: JSON.stringify(patch) });
}

/** Sign an account out through its CLI. */
export async function signOutCliAccount(provider: string, id: string): Promise<void> {
  await change(provider, `${accountPath(provider, id)}/logout`, { method: "POST" }, accountLogin(provider, id));
}

/** Sign an account out and move its folder to the Trash. */
export async function removeCliAccount(provider: string, id: string): Promise<void> {
  await change(provider, accountPath(provider, id), { method: "DELETE" }, accountLogin(provider, id));
}

/** Whether an account is signed in; null when its CLI does not say. */
export async function cliAccountSignedIn(provider: string, id: string): Promise<boolean | null> {
  const login = accountLogin(provider, id);
  try {
    const { signed_in } = await call<{ signed_in: boolean | null }>(`${accountPath(provider, id)}/status`);
    // The limit card also offers an account whose CLI does not say.
    noteSignIn(login, signed_in !== false);
    return signed_in;
  } catch (error) {
    // A failed read leaves the sign-in unknown, but the limit card then does not offer the account,
    // so it counts as not usable and the next good answer reaches the card.
    noteSignIn(login, false);
    throw error;
  }
}

/** The accounts, and the ones `chat` uses. A chat that the server lost has a list but no known account. */
async function loadAccounts(chat: string | null): Promise<{ data: CliAccounts; lost: boolean }> {
  if (!chat) return { data: await call<CliAccounts>(BASE), lost: false };
  try {
    return { data: await call<CliAccounts>(`${BASE}?chat=${encodeURIComponent(chat)}`), lost: false };
  } catch (error) {
    if (!(error instanceof CliAccountError) || error.status !== 404) throw error;
    const data = await call<CliAccounts>(BASE);
    // With one account there is nothing to mistake.
    const chat_unreadable = Object.keys(data.accounts).filter((cli) => data.accounts[cli]!.length > 1);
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
  const [loaded, setLoaded] = React.useState<{ chat: string | null; data: CliAccounts } | null>(null);
  const [failed, setFailed] = React.useState<{ chat: string | null } | null>(null);
  const [tries, setTries] = React.useState(0);
  const reload = React.useCallback(() => setTries((n) => n + 1), []);
  React.useEffect(() => {
    if (!local) return;
    window.addEventListener(ACCOUNTS_CHANGED_EVENT, reload);
    return () => window.removeEventListener(ACCOUNTS_CHANGED_EVENT, reload);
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
  return { data: loaded && loaded.chat === chat ? loaded.data : null, error: failed?.chat === chat, reload };
}

/** The accounts of a chat that hold for each of its CLIs, whichever model runs. */
export interface ChatCliAccounts {
  data: CliAccounts | null;
  error: boolean;
  reload: () => void;
  /** The accounts of the model list (`listAccountsOf`); empty for the default accounts. */
  listAccounts: string;
  /** What a new chat with this chat's messages must keep. */
  carried: Record<string, string>;
}

/** Load a chat's accounts. `onPick` stores a pick, as the model menu does. */
export function useChatCliAccounts({
  chat,
  picks,
  turn,
  onPick,
}: {
  chat: string | null;
  picks: Readonly<Record<string, string>>;
  turn: unknown;
  onPick: (provider: string, account: string) => void;
}): ChatCliAccounts {
  const local = isLocalMode();
  const { data, error, reload } = useCliAccounts(chat, turn);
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
  // Another chat's accounts load in a moment, and most chats use the same ones.
  const loading = !data && !error;
  const listed = listAccountsOf(data, picks);
  const [lastListed, setLastListed] = React.useState(listed);
  if (!loading && lastListed !== listed) setLastListed(listed);
  return { data, error, reload, listAccounts: loading ? lastListed : listed, carried };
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
  return { provider, account, failed: error && !data && ACCOUNT_CLIS.some((cli) => cli === provider) };
}
