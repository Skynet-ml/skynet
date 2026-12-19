"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import type { HostCliProvider, RegistryAgent } from "../lib/add-provider";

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

/** Search the ACP registry for agents that run on this Mac; nothing installs. */
export async function searchRegistryAgents(query: string): Promise<RegistryAgent[]> {
  const body = await call<{ agents: RegistryAgent[] }>(
    `${BASE}/registry?query=${encodeURIComponent(query)}`,
  );
  return body.agents;
}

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
} {
  const local = isLocalMode();
  const [providers, setProviders] = React.useState<HostCliProvider[] | null>(null);
  const [error, setError] = React.useState(false);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    if (!local) return;
    let active = true;
    setError(false);
    call<{ providers: HostCliProvider[] }>(BASE)
      .then((body) => {
        if (active) setProviders(body.providers);
      })
      .catch(() => {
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
    [],
  );
  const remove = React.useCallback(async (id: string) => {
    const body = await call<{ providers: HostCliProvider[] }>(`${BASE}/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
    setProviders(body.providers);
  }, []);
  const reload = React.useCallback(() => setTries((n) => n + 1), []);
  return { providers, error, reload, save, remove };
}
