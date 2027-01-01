/*
 * The user's model choices for each local CLI: favorites, hidden models, their order and typed ids.
 * The chat engine keeps all but the typed ids. Without the engine, the CLI's settings keep them.
 * The chat menu and the settings share this copy.
 */
import * as React from "react";
import {
  getCliSettings,
  updateCliSettings,
  type CliSettings,
  type CliSettingsChange,
} from "@/shared/lib/api";
import {
  NO_MODEL_PREFS,
  type CliModelPrefs,
  type PrefsByCli,
} from "@/shared/lib/cli-model-list";

let known: PrefsByCli = new Map();
const loads = new Map<string, Promise<void>>();
const saves = new Map<string, Promise<unknown>>();
const listeners = new Set<() => void>();

function keep(cli: string, prefs: CliModelPrefs) {
  known = new Map(known).set(cli, prefs);
  for (const tell of listeners) tell();
}

function prefsOf(settings: CliSettings): CliModelPrefs {
  const list = (key: string) => {
    const field = settings.fields.find((each) => each.key === key);
    if (!field) return null;
    return Array.isArray(field.value) ? field.value : [];
  };
  return {
    favoriteModels: list("favoriteModels") ?? [],
    hiddenModels: list("hiddenModels") ?? [],
    modelOrder: list("modelOrder") ?? [],
    customModels: list("customModels"),
  };
}

/** Load the choices of one CLI once. A failed load runs again on the next call. */
export function loadCliModelPrefs(cli: string): Promise<void> {
  let load = loads.get(cli);
  if (!load) {
    load = getCliSettings(cli).then((settings) => keep(cli, prefsOf(settings)));
    loads.set(cli, load);
    load.catch(() => loads.delete(cli));
  }
  return load;
}

/** Change the choices of one CLI. They show at once, and a refused change goes back. */
export async function saveCliModelPrefs(cli: string, change: Partial<CliModelPrefs>): Promise<void> {
  keep(cli, { ...(known.get(cli) ?? NO_MODEL_PREFS), ...change });
  // Two requests can arrive in the wrong order, so each change waits for the one before it.
  const request = (saves.get(cli) ?? Promise.resolve()).then(() =>
    updateCliSettings(cli, { values: change as CliSettingsChange["values"] }),
  );
  saves.set(
    cli,
    request.catch(() => {}),
  );
  try {
    await request;
  } catch (error) {
    loads.delete(cli);
    await loadCliModelPrefs(cli).catch(() => {});
    throw error;
  }
}

function subscribe(tell: () => void) {
  listeners.add(tell);
  return () => {
    listeners.delete(tell);
  };
}
const read = () => known;

/** The known choices of every CLI. It loads those of `clis`; until then a CLI has none. */
export function useCliModelPrefs(clis: readonly string[]): PrefsByCli {
  const key = clis.join("\n");
  React.useEffect(() => {
    // Without the choices the menu shows the CLI's own list.
    for (const cli of key ? key.split("\n") : []) loadCliModelPrefs(cli).catch(() => {});
  }, [key]);
  return React.useSyncExternalStore(subscribe, read, read);
}

