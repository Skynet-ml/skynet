"use client";

import * as React from "react";
import { toast } from "react-toastify";
import { engineCall } from "@/features/local-engine";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { registryMatches, type HostCliProvider, type RegistryAgent } from "../lib/add-provider";
import { engineReady } from "../lib/engine-accounts";
import {
  agreeEngineSignIn,
  cancelEngineSignIn,
  engineSignInState,
  isEngineSignIn,
  readEngineSignIn,
  sendEngineSignIn,
  startEngineSignIn,
} from "../lib/engine-sign-in";

const BASE = "/local/host-cli/providers";

/** Call the Mac app's provider routes and return the JSON body. */
async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${path}`, {
    ...init,
    headers: init.body ? { "Content-Type": "application/json" } : undefined,
  });
  if (!res.ok) throw new Error(`providers: ${res.status}`);
  return (await res.json()) as T;
}

// The registry's answer to the empty search, which the add-provider dialog shows first.
let firstRegistryPage: RegistryAgent[] | null = null;

/**
 * Search the ACP registry for agents that run on this Mac; nothing installs.
 * The engine finds and sorts the agents; Skynet's list says which ones it offers, and their state.
 */
export async function searchRegistryAgents(query: string): Promise<RegistryAgent[]> {
  if (query && (await engineReady())) {
    try {
      const [found, listed] = await Promise.all([
        engineCall<ReadonlyArray<{ readonly id: string }>>("providers", "searchRegistry", query),
        searchRegistryAgents(""),
      ]);
      return registryMatches(listed, found);
    } catch {
      // Skynet's own search below still answers.
    }
  }
  const body = await call<{ agents: RegistryAgent[] }>(
    `${BASE}/registry?query=${encodeURIComponent(query)}`,
  );
  if (!query) firstRegistryPage = body.agents;
  return body.agents;
}

/** The last answer to a search, when the app keeps one; only the empty search is kept. */
export function cachedRegistryAgents(query: string): RegistryAgent[] | null {
  return query ? null : firstRegistryPage;
}

/** Load the registry's first page before the dialog opens, so it opens complete. */
export function preloadRegistryAgents(): void {
  void searchRegistryAgents("").catch(() => {});
}

// The last list this window loaded. A reopen shows it at once and loads a
// fresh copy behind it, so only the first open waits for the Mac app.
let lastProviders: HostCliProvider[] | null = null;
let providersLoad: Promise<HostCliProvider[]> | null = null;
// Grows with each save or removal: a load that started before one holds the old list.
let providersRevision = 0;

/** Whether a load of the provider list runs now. */
export const providersLoading = () => providersLoad !== null;

/** Load the provider list; callers that ask while a load runs share it. */
function loadProviders(): Promise<HostCliProvider[]> {
  if (providersLoad) return providersLoad;
  const revision = providersRevision;
  const load: Promise<HostCliProvider[]> = call<{ providers: HostCliProvider[] }>(BASE)
    .then(
      (body) =>
        revision === providersRevision ? (lastProviders = body.providers) : loadProviders(),
      (error) => {
        if (revision === providersRevision) throw error;
        return loadProviders();
      },
    )
    .finally(() => {
      if (providersLoad === load) providersLoad = null;
    });
  providersLoad = load;
  return load;
}

/** The wait of a view for the provider list. A load that another view began teaches it no time. */
export function useProvidersWait(loading: boolean, failed: boolean): Wait | null {
  const [joined] = React.useState(providersLoading);
  return useWait({ key: "cli-settings-list", active: loading, failed: failed || joined });
}

/** An ACP agent that the user runs with their own command. The arguments go to the program as they are. */
export type OwnAgent = { name: string; command: string; args: string[] };

/**
 * The Mac app's providers, with install state, and the calls that change them.
 * Each change returns the new list. Hosted builds load nothing.
 */
export function useHostCliProviders(): {
  providers: HostCliProvider[] | null;
  error: boolean;
  reload: () => void;
  save: (id: string, choice: { enabled: boolean; label: string | null }) => Promise<void>;
  remove: (id: string) => Promise<void>;
  addOwn: (agent: OwnAgent) => Promise<{ id: string } | { refused: string }>;
} {
  const local = isLocalMode();
  const [error, setError] = React.useState(false);
  const [providers, setRows] = React.useState<HostCliProvider[] | null>(lastProviders);
  /** Show the list that a save or a removal answered with; a load on its way is older. */
  const setProviders = React.useCallback((rows: HostCliProvider[]) => {
    providersRevision += 1;
    providersLoad = null;
    lastProviders = rows;
    setRows(rows);
    setError(false);
  }, []);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    if (!local) return;
    let active = true;
    // The error stays until a load succeeds, so a retry does not flash a loading state.
    loadProviders()
      .then((rows) => {
        if (!active) return;
        setError(false);
        setRows(rows);
      })
      .catch(() => {
        // The last list stays on screen; its callers decide if the error shows with it.
        if (active) setError(true);
      });
    return () => {
      active = false;
    };
  }, [local, tries]);
  const save = React.useCallback(
    async (id: string, choice: { enabled: boolean; label: string | null }) => {
      const body = await call<{ providers: HostCliProvider[] }>(
        `${BASE}/${encodeURIComponent(id)}`,
        { method: "PUT", body: JSON.stringify(choice) },
      );
      setProviders(body.providers);
    },
    [setProviders],
  );
  const remove = React.useCallback(
    async (id: string) => {
      const body = await call<{ providers: HostCliProvider[]; files_left: boolean }>(
        `${BASE}/${encodeURIComponent(id)}`,
        {
          method: "DELETE",
        },
      );
      setProviders(body.providers);
      if (body.files_left) toast.warning(msg("local_providers.files_left"));
    },
    [setProviders],
  );
  // A refused agent returns the reason's code; only a failed call throws.
  const addOwn = React.useCallback(
    async (agent: OwnAgent) => {
      const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${BASE}/local-agents`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(agent),
      });
      if (res.status === 422) {
        const body = (await res.json().catch(() => null)) as { detail?: { code?: string } } | null;
        return { refused: body?.detail?.code ?? "local_agent" };
      }
      if (!res.ok) throw new Error(`providers: ${res.status}`);
      const body = (await res.json()) as { id: string; providers: HostCliProvider[] };
      setProviders(body.providers);
      return { id: body.id };
    },
    [setProviders],
  );
  const reload = React.useCallback(() => setTries((n) => n + 1), []);
  return { providers, error, reload, save, remove, addOwn };
}

/** A sign-in that the Mac app runs in a login shell. */
export type HostLogin = {
  provider: string;
  /** A sign-in, or an install that runs in the same terminal. */
  kind: "login" | "install";
  status: "running" | "done" | "failed";
  method: string | null;
  url: string | null;
  user_code: string | null;
  /** The CLI opens the sign-in page itself, so the app must not open it too. */
  opens_page: boolean;
  /** The agent asks before the user opens `url`, and waits for the answer. */
  needs_consent?: boolean;
  exit_code: number | null;
  error: string | null;
  /** The last lines that a registry agent's login command printed before it failed. */
  detail?: string | null;
};

/** The sign-in with the shell output after an offset, and the offset to ask for next. */
export type HostLoginOutput = HostLogin & { data: string; offset: number };

const loginPath = (id: string) => `${BASE}/${encodeURIComponent(id)}/login`;

/** Read the shell output after `since`; the backend waits up to 10 s for new output. */
export function readHostLoginOutput(id: string, since: number): Promise<HostLoginOutput> {
  if (isEngineSignIn(id)) return readEngineSignIn(id, since);
  return call<HostLoginOutput>(`${loginPath(id)}/output?since=${since}`);
}

/** Send keys to the shell, as the terminal gives them. */
export function sendHostLogin(id: string, data: string): Promise<HostLogin> {
  if (isEngineSignIn(id)) return sendEngineSignIn(id, data);
  return call<HostLogin>(`${loginPath(id)}/input`, {
    method: "POST",
    body: JSON.stringify({ data }),
  });
}

/** Agree to the page that an agent asks to open; only the engine's sign-ins ask. */
export const agreeHostLogin = (id: string): Promise<HostLogin> => agreeEngineSignIn(id);

/** Give the shell the terminal's size in cells. */
export function resizeHostLogin(id: string, cols: number, rows: number): Promise<HostLogin> {
  if (isEngineSignIn(id)) return Promise.resolve(engineSignInState(id));
  return call<HostLogin>(`${loginPath(id)}/resize`, {
    method: "POST",
    body: JSON.stringify({ cols, rows }),
  });
}

/**
 * Whether the provider's CLI is signed in now; ``null`` when it cannot tell. ``ready`` says whether
 * it can work: it is signed in, or it cannot tell but has models.
 */
export function getLoginStatus(
  id: string,
): Promise<{ signed_in: boolean | null; ready?: boolean }> {
  return call(`${loginPath(id)}/status`);
}

/** Stop the sign-in. */
export async function cancelHostLogin(id: string): Promise<void> {
  if (isEngineSignIn(id)) return cancelEngineSignIn(id);
  await call<{ cancelled: boolean }>(loginPath(id), { method: "DELETE" });
}

/**
 * Start the provider's sign-in or install; one that runs already starts again.
 * A refused start returns its reason, for example `not_installed`.
 */
export async function startHostLogin(
  id: string,
  kind: HostLogin["kind"] = "login",
): Promise<HostLogin | { refused: string }> {
  if (kind === "login") {
    const login = await startEngineSignIn(id);
    if (login) return login;
  }
  const path = `${BASE}/${encodeURIComponent(id)}/${kind}`;
  const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${path}`, {
    method: "POST",
  });
  if (res.ok) return (await res.json()) as HostLogin;
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
  return { refused: typeof body?.detail === "string" ? body.detail : "start_failed" };
}
