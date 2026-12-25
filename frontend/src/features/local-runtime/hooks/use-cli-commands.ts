"use client";

import * as React from "react";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { ACCOUNTS_CHANGED_EVENT } from "../lib/cli-accounts";

/** The slash commands that a CLI listed, with the CLI's name. */
export interface CliCommandList {
  label: string;
  commands: Array<{ name: string; description: string; hint: string; aliases: string[] }>;
  /** The CLI still loads some of its commands. */
  more?: boolean;
}

const MORE_DELAY_MS = 1000;
const MAX_DELAY_MS = 30_000;

/**
 * The slash commands of the chat's CLI for its account and folder, or null while they are not known.
 * They load again with the CLI's models (a CLI update, a sign-in), when the window gets the focus
 * (an update from another window or a terminal) and when `turn` changes (a turn can bring a new
 * list). The backend keeps the list, so most loads start no CLI. A failed load keeps the last list.
 * While the CLI still loads commands they load again each second, so an open menu gets the new rows.
 * A failed load does not end that; each failure in a row doubles the delay.
 */
export function useCliCommands(
  provider: string | null,
  account: string | null,
  folder: string | null,
  turn: unknown,
): CliCommandList | null {
  const local = isLocalMode();
  const query = new URLSearchParams();
  if (provider) query.set("provider", provider);
  if (account) query.set("account", account);
  if (folder) query.set("folder", folder);
  const search = local && provider && account ? query.toString() : null;
  const [loaded, setLoaded] = React.useState<{ search: string; list: CliCommandList } | null>(null);
  // The search whose last list was not full. It outlives the effect, as the list on screen does.
  const partial = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (search === null) return;
    let latest = 0;
    let delay = MORE_DELAY_MS;
    let again: ReturnType<typeof setTimeout> | undefined;
    const load = () => {
      const mine = ++latest;
      clearTimeout(again);
      void fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/host-cli/commands?${search}`, {
        method: "GET",
      })
        .then((res) => (res.ok ? (res.json() as Promise<CliCommandList>) : null))
        .catch(() => null)
        .then((list) => {
          // An answer from before an update must not replace the newer one.
          if (mine !== latest) return;
          if (list) {
            setLoaded({ search, list });
            partial.current = list.more ? search : null;
          }
          delay = list ? MORE_DELAY_MS : Math.min(2 * delay, MAX_DELAY_MS);
          if (partial.current === search) again = setTimeout(load, delay);
        });
    };
    load();
    const events = [PROVIDERS_CHANGED_EVENT, ACCOUNTS_CHANGED_EVENT, "focus"];
    for (const event of events) window.addEventListener(event, load);
    return () => {
      latest = -1;
      clearTimeout(again);
      for (const event of events) window.removeEventListener(event, load);
    };
  }, [search, turn]);
  return loaded && loaded.search === search ? loaded.list : null;
}
