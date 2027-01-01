/*
 * The options that a local CLI's model has besides effort: Codex's speed, Claude's thinking, an ACP
 * agent. This browser keeps the picks for each model, and a turn sends the ones its model still offers.
 */
import * as React from "react";
import type { ModelOption } from "@/shared/types/api";

export type OptionPicks = Readonly<Record<string, string | boolean>>;
type PicksByModel = Readonly<Record<string, OptionPicks>>;

/** Codex's speed. A model with it has no Fast toggle, because the two set the same thing. */
export const SERVICE_TIER = "service_tier";

const STORAGE_KEY = "skynet:model-options";
// The server refuses a turn with more or longer entries.
const MAX_ENTRIES = 16;
const MAX_LENGTH = 200;
const NONE: PicksByModel = {};

let picks: PicksByModel | null = null;
let offered: ReadonlyMap<string, readonly ModelOption[]> = new Map();
const listeners = new Set<() => void>();

function stored(): PicksByModel {
  try {
    const value: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "null");
    return value && typeof value === "object" && !Array.isArray(value) ? (value as PicksByModel) : NONE;
  } catch {
    return NONE;
  }
}

/** The picks of every model. A turn takes them when the user sends it, so a later pick does not change it. */
export function readOptionPicks(): PicksByModel {
  if (typeof window === "undefined") return NONE;
  return (picks ??= stored());
}

/** Keep the pick of one option for `model`. */
export function setOptionPick(model: string, option: string, value: string | boolean): void {
  const all = readOptionPicks();
  picks = { ...all, [model]: { ...all[model], [option]: value } };
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(picks));
  } catch {
    // With no storage the picks last until the page closes.
  }
  for (const tell of listeners) tell();
}

function subscribe(tell: () => void) {
  const changed = (event: StorageEvent) => {
    if (event.key !== STORAGE_KEY) return;
    picks = null;
    tell();
  };
  listeners.add(tell);
  window.addEventListener("storage", changed);
  return () => {
    listeners.delete(tell);
    window.removeEventListener("storage", changed);
  };
}

/** The picks of every model, kept current. */
export function useOptionPicks(): PicksByModel {
  return React.useSyncExternalStore(subscribe, readOptionPicks, () => NONE);
}

/** Note the options of the models that the local backend listed. */
export function noteModelOptions(rows: ReadonlyArray<{ value: string; options?: ModelOption[] }>): void {
  offered = new Map([...offered, ...rows.map((row) => [row.value, row.options ?? []] as const)]);
}

/** Whether a model with these `options` sets its speed with the service tier and not with fast mode. */
export function hasServiceTier(options: readonly ModelOption[] | undefined): boolean {
  return !!options?.some((option) => option.id === SERVICE_TIER);
}

/** Whether `model` sets its speed with the service tier, from the last list of its CLI. */
export function modelHasServiceTier(model: string | null): boolean {
  return !!model && hasServiceTier(offered.get(model));
}

/** The pick of `option`, or its default when there is no pick that it still offers. */
export function optionValue(option: ModelOption, saved: OptionPicks | undefined): string | boolean | null {
  const pick = saved?.[option.id];
  const valid =
    option.type === "boolean" ? typeof pick === "boolean" : option.choices.some((choice) => choice.id === pick);
  return valid ? pick! : option.default;
}

/** The label of the picked service tier, or null while the model runs at its default one. */
export function pickedTierLabel(
  options: readonly ModelOption[] | undefined,
  saved: OptionPicks | undefined,
): string | null {
  const tier = options?.find((option) => option.id === SERVICE_TIER);
  if (tier?.type !== "select") return null;
  const value = optionValue(tier, saved);
  if (value === (tier.default ?? "default")) return null;
  return tier.choices.find((choice) => choice.id === value)?.label ?? null;
}

/** What a turn of `model` sends: only what the user picked and the model still offers. */
export function turnModelOptions(
  model: string | null,
  all: PicksByModel,
): Record<string, string | boolean> | undefined {
  const saved = model ? all[model] : undefined;
  if (!model || !saved) return undefined;
  const sent = (offered.get(model) ?? [])
    .filter((option) => option.id in saved && optionValue(option, saved) === saved[option.id])
    .map((option) => [option.id, saved[option.id]!] as const)
    .filter(([id, value]) => id.length <= MAX_LENGTH && String(value).length <= MAX_LENGTH)
    .slice(0, MAX_ENTRIES);
  return sent.length ? Object.fromEntries(sent) : undefined;
}
