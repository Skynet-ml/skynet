"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";
import {
  ACCOUNTS_CHANGED_EVENT,
  chatAccount,
  type ChatAccount,
  type CliAccount,
  type CliAccounts,
} from "../lib/cli-accounts";
import { hostCliProvider } from "../lib/local-models";

const BASE = "/local/host-cli/accounts";

/** An account's name; the first account has none until the user names it. */
export const cliAccountName = (account: { name: string }) => account.name || msg("cli_accounts.this_mac");

/** A refused change; `message` is the backend's reason. */
export class CliAccountError extends Error {}

/** Call the Mac app's account routes and return the JSON body. */
async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${path}`, {
    ...init,
    headers: init.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (res.ok) return (await res.json()) as T;
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
  throw new CliAccountError(typeof body?.detail === "string" ? body.detail : "failed");
}

/** Run a change, then tell every open list to load again, also after a change that failed halfway. */
async function change<T>(path: string, init: RequestInit): Promise<T> {
  try {
    return await call<T>(path, init);
  } finally {
    window.dispatchEvent(new Event(ACCOUNTS_CHANGED_EVENT));
  }
}

const accountPath = (provider: string, id: string) =>
  `${BASE}/${encodeURIComponent(provider)}/${encodeURIComponent(id)}`;

/** Add an account; it is not signed in yet. */
export async function addCliAccount(provider: string, name: string): Promise<CliAccount> {
  const body = await change<{ account: CliAccount }>(BASE, {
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
  await change(accountPath(provider, id), { method: "PATCH", body: JSON.stringify(patch) });
}

/** Sign an account out through its CLI. */
export async function signOutCliAccount(provider: string, id: string): Promise<void> {
  await change(`${accountPath(provider, id)}/logout`, { method: "POST" });
}

/** Sign an account out and move its folder to the Trash. */
export async function removeCliAccount(provider: string, id: string): Promise<void> {
  await change(accountPath(provider, id), { method: "DELETE" });
}

/** Whether an account is signed in; null when its CLI does not say. */
export async function cliAccountSignedIn(provider: string, id: string): Promise<boolean | null> {
  return (await call<{ signed_in: boolean | null }>(`${accountPath(provider, id)}/status`)).signed_in;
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
  const [error, setError] = React.useState(false);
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
    call<CliAccounts>(chat ? `${BASE}?chat=${encodeURIComponent(chat)}` : BASE)
      .then((data) => {
        if (!active) return;
        setError(false);
        setLoaded({ chat, data });
      })
      .catch(() => {
        if (active) setError(true);
      });
    return () => {
      active = false;
    };
  }, [local, chat, turn, tries]);
  // Another chat's answer says nothing about this chat's account.
  return { data: loaded && loaded.chat === chat ? loaded.data : null, error, reload };
}

/** The CLI that runs `model`, and the account a chat's next message uses; no account when there is no choice. */
export function useChatCliAccount({
  chat,
  model,
  picks,
  turn,
}: {
  chat: string | null;
  model: string | null | undefined;
  picks: Readonly<Record<string, string>>;
  turn: unknown;
}): { provider: string | null; account: ChatAccount | null } {
  const { data } = useCliAccounts(chat, turn);
  const provider = hostCliProvider(model);
  return { provider, account: chatAccount(data, provider, provider ? picks[provider] : undefined) };
}
