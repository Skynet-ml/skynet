/*
 * How the user's model choices arrange the models of a local CLI.
 *
 * The list rules are ported from T3 Code (MIT License, Copyright (c) 2026 T3 Tools Inc.):
 * packages/client-runtime/src/providerModels.ts and customModelEditor.ts.
 */

/** Lists of the CLI's own model ids, without the CLI's prefix. */
export interface CliModelPrefs {
  favoriteModels: readonly string[];
  hiddenModels: readonly string[];
  modelOrder: readonly string[];
  /** The ids that the user typed; null for a CLI that takes none. */
  customModels: readonly string[] | null;
}

export type PrefsByCli = ReadonlyMap<string, CliModelPrefs>;

export const NO_MODEL_PREFS: CliModelPrefs = {
  favoriteModels: [],
  hiddenModels: [],
  modelOrder: [],
  customModels: null,
};
const MAX_MODEL_ID_LENGTH = 256;
const LONG_CONTEXT = "[1m]";

/** The CLI's own id of a `<cli>/<model>` pick. */
export const cliModelId = (value: string) => value.slice(value.indexOf("/") + 1);

/** `rows` in the saved order, favorites first. A model that the order does not name goes last. */
export function orderCliModels<Row extends { value: string }>(
  rows: readonly Row[],
  { favoriteModels, modelOrder }: Pick<CliModelPrefs, "favoriteModels" | "modelOrder">,
): Row[] {
  const place = new Map(modelOrder.map((model, index) => [model, index]));
  const favorites = new Set(favoriteModels);
  const rank = (row: Row) => place.get(cliModelId(row.value)) ?? modelOrder.length;
  const sorted = [...rows].sort((a, b) => rank(a) - rank(b));
  const isFavorite = (row: Row) => favorites.has(cliModelId(row.value));
  return [...sorted.filter(isFavorite), ...sorted.filter((row) => !isFavorite(row))];
}

/** The full order to save after `model` moves one place, or null when it is at the end of its group. */
export function moveCliModel(
  rows: ReadonlyArray<{ value: string }>,
  favoriteModels: readonly string[],
  model: string,
  step: -1 | 1,
): string[] | null {
  const order = rows.map((row) => cliModelId(row.value));
  const from = order.indexOf(model);
  const other = order[from + step];
  if (from < 0 || other === undefined) return null;
  if (favoriteModels.includes(other) !== favoriteModels.includes(model)) return null;
  order[from + step] = model;
  order[from] = other;
  return order;
}

/** The row that shows `value`: the 1M context of a model is a choice of its row, not a row. */
export function menuRowValue(value: string, rows: ReadonlyArray<{ value: string }>): string {
  if (!value.endsWith(LONG_CONTEXT)) return value;
  const base = value.slice(0, -LONG_CONTEXT.length);
  return rows.some((row) => row.value === base) ? base : value;
}

/** The 200K and 1M ids of a model that runs with both, or null. */
export function contextChoice(
  value: string | null,
  rows: ReadonlyArray<{ value: string }>,
): { base: string; long: string } | null {
  if (!value) return null;
  const base = menuRowValue(value, rows);
  const long = `${base}${LONG_CONTEXT}`;
  return rows.some((row) => row.value === base) && rows.some((row) => row.value === long)
    ? { base, long }
    : null;
}

/**
 * The menu's rows with the user's choices: each CLI's favorites first, then its saved order, without
 * its hidden models. The model in use and the typed models always show. Other rows keep their places.
 */
export function arrangeCliModels<Row extends { value: string }>(
  rows: readonly Row[],
  cliOf: (row: Row) => string | null,
  prefs: PrefsByCli,
  current: string | null,
): Row[] {
  const groups = new Map<string | null, Row[]>();
  for (const row of rows) {
    const cli = cliOf(row);
    groups.set(cli, [...(groups.get(cli) ?? []), row]);
  }
  const used = current && menuRowValue(current, rows);
  return [...groups].flatMap(([cli, own]) => {
    if (cli === null) return own;
    const choices = prefs.get(cli) ?? NO_MODEL_PREFS;
    const hidden = new Set(choices.hiddenModels);
    const shown = own.filter((row) => {
      if (menuRowValue(row.value, own) !== row.value) return false;
      const model = cliModelId(row.value);
      return !hidden.has(model) || row.value === used || !!choices.customModels?.includes(model);
    });
    return orderCliModels(shown, choices);
  });
}

/** What is wrong with a typed model id, or null. `listed` holds the CLI's own ids. */
export function typedModelProblem(
  model: string,
  listed: readonly string[],
  saved: readonly string[],
): "empty" | "invalid" | "listed" | "saved" | null {
  if (!model) return "empty";
  if (model.length > MAX_MODEL_ID_LENGTH || model.startsWith("-") || /\s/.test(model)) return "invalid";
  if (listed.includes(model)) return "listed";
  return saved.includes(model) ? "saved" : null;
}
