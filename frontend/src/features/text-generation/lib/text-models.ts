import { pairedMay } from "@/shared/lib/paired-may";
import { engineCall } from "@/features/local-engine";
import type { ModelChoice, TextGeneratorInfo } from "@/features/local-engine/types";
import { engineModelMenu, engineReady, readEngineLists, type EngineMenu } from "@/features/local-runtime";

/** The user added, changed or removed a model API of their own. */
export const TEXT_GENERATORS_CHANGED_EVENT = "skynet:text-generators-changed";
/** The general model or rules changed, and a project can follow them. */
export const TEXT_RULES_CHANGED_EVENT = "skynet:text-rules-changed";

/** Everything the menus of the text models need. */
export interface TextModels {
  lists: NonNullable<Awaited<ReturnType<typeof readEngineLists>>>;
  /** The model that writes the short texts without a choice of their own. */
  common: ModelChoice;
  choices: ReadonlyArray<{ account: string; models: readonly string[] }>;
  generators: readonly TextGeneratorInfo[];
}

/** The user's own model APIs. A failed read counts as none: the CLI models must still show. */
const readGenerators = async (): Promise<readonly TextGeneratorInfo[]> => {
  if (!pairedMay("POST /local/engine/v1/textGeneration/generators")) return [];
  return engineCall<readonly TextGeneratorInfo[]>("textGeneration", "generators").then(
    (read) => (Array.isArray(read) ? read : []),
    () => [],
  );
};

/** Reads the models that can write a text. */
export async function readTextModels(): Promise<TextModels | "off" | "failed"> {
  if (!(await engineReady())) return "off";
  try {
    const [lists, { model, choices }, generators] = await Promise.all([
      readEngineLists(),
      engineCall<{ model: ModelChoice; choices: TextModels["choices"] }>("textGeneration", "get"),
      readGenerators(),
    ]);
    return lists ? { lists, common: model, choices, generators } : "failed";
  } catch {
    return "failed";
  }
}

export interface TextMenu extends Omit<EngineMenu, "value"> {
  /** Null when the menu has no such model: the user's model API is gone, or it cannot do this work. */
  value: string | null;
}

/**
 * The menu for `current`. `agentsOnly` leaves out the user's model APIs, for work that needs a coding agent.
 * `readersOnly` also leaves out the agents that cannot look through a folder before they write.
 */
export function textMenu(
  { lists, choices, generators }: TextModels,
  current: ModelChoice,
  agentsOnly = false,
  readersOnly = false,
): TextMenu {
  const offered = agentsOnly || readersOnly ? [] : generators;
  const blind = new Set(
    readersOnly ? lists.accounts.filter((each) => each.readsFolder === false).map((each) => each.account) : [],
  );
  // The choice of now stays in the menu, so the user sees what is set.
  const able = choices.filter(({ account }) => account === current.account || !blind.has(account));
  const menu = engineModelMenu(lists, able, current, offered);
  const known =
    offered.some(({ id }) => id === current.account) ||
    [...lists.accounts, ...lists.clis, ...choices].some(({ account }) => account === current.account);
  // Without this a removed model API would show as its internal id.
  return known ? menu : { ...menu, value: null, models: menu.models.filter(({ value }) => value !== menu.value) };
}
