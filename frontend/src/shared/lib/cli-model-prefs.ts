/*
 * The user's model choices for each local CLI: favorites, hidden models, their order and typed ids.
 * The chat engine keeps all but the typed ids. Without the engine, the CLI's settings keep them.
 * The chat menu and the settings share this copy.
 */
import * as React from "react";
import {
  getCliSettings,
  updateCliSettings,
  type CliListChange,
  type CliSettings,
} from "@/shared/lib/api";
import {
  NO_MODEL_PREFS,
  type CliModelPrefs,
  type PrefsByCli,
} from "@/shared/lib/cli-model-list";
import { PROVIDERS_CHANGED_EVENT } from "@/shared/lib/providers-changed";

let known: PrefsByCli = new Map();
const loads = new Map<string, Promise<void>>();
/** Every CLI that a page asked for, also one whose load failed. */
const asked = new Set<string>();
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

/** Read the choices of one CLI. An answer from before a change of the user does not count. */
async function readPrefs(cli: string): Promise<CliModelPrefs> {
  for (;;) {
    const save = saves.get(cli);
    await save;
    const settings = await getCliSettings(cli);
    if (saves.get(cli) === save) return prefsOf(settings);
  }
}

/** Load the choices of one CLI once. A failed load runs again on the next call. */
export function loadCliModelPrefs(cli: string): Promise<void> {
  asked.add(cli);
  const running = loads.get(cli);
  if (running) return running;
  const load: Promise<void> = readPrefs(cli).then((prefs) => {
    if (loads.get(cli) !== load) return loadCliModelPrefs(cli);
    keep(cli, prefs);
  });
  loads.set(cli, load);
  load.catch(() => {
    if (loads.get(cli) === load) loads.delete(cli);
  });
  return load;
}

// Without the engine the choices come from the settings file. The engine's own can differ.
if (typeof window !== "undefined") {
  window.addEventListener(PROVIDERS_CHANGED_EVENT, () => {
    for (const cli of asked) {
      loads.delete(cli);
      loadCliModelPrefs(cli).catch(() => {});
    }
  });
}

/** What one change does to a list. A move has no added or removed model, so it sends the whole order. */
function listChange(before: readonly string[], after: readonly string[]): CliListChange | string[] {
  const add = after.filter((model) => !before.includes(model));
  const remove = before.filter((model) => !after.includes(model));
  const same = [...before.filter((model) => after.includes(model)), ...add];
  return same.every((model, index) => model === after[index]) ? { add, remove } : [...after];
}

/** Change the choices of one CLI. They show at once, and a refused change goes back. */
export async function saveCliModelPrefs(cli: string, change: Partial<CliModelPrefs>): Promise<void> {
  const before = known.get(cli) ?? NO_MODEL_PREFS;
  const values = Object.fromEntries(
    (Object.keys(change) as Array<keyof CliModelPrefs>).map((key) => [
      key,
      listChange(before[key] ?? [], change[key] ?? []),
    ]),
  );
  keep(cli, { ...before, ...change });
  // Two requests can arrive in the wrong order, so each change waits for the one before it.
  const request = (saves.get(cli) ?? Promise.resolve()).then(() =>
    updateCliSettings(cli, { values }),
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

