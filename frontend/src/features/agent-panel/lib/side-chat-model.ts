/** The pick of the model menu that a chat of the engine runs on: the reverse of `engineModelChoice`. */
import { providerOfEngineAccount } from "@/features/local-runtime";
import type { ModelChoice } from "@/features/local-engine/types";

export interface MenuPick {
  readonly model: string | null;
  readonly effort: string | null;
}

export function menuPick({ account, model, options = {} }: ModelChoice): MenuPick {
  const effort = options.ultracode === true ? "ultracode" : (options.reasoningEffort ?? options.effort);
  return {
    model: `${providerOfEngineAccount(account)}/${model}`,
    effort: typeof effort === "string" && effort !== "none" ? effort : null,
  };
}
