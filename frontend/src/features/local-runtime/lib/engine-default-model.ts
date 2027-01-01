/** The model that each new chat starts with. The engine keeps it: one model for all CLIs. */
import { engineCall } from "@/features/local-engine";
import { engineReady } from "./engine-accounts";
import { providerOfEngineAccount, type EngineModelChoice } from "./engine-model-menu";
import { engineModelChoice } from "./engine-models";

export const DEFAULT_MODEL_EVENT = "skynet:default-model-changed";

/** Skynet's id (`<provider>/<model>`) of the default model, or null: none is set, or the engine is off. */
export async function readDefaultModel(): Promise<string | null> {
  if (!(await engineReady())) return null;
  const { defaultModel } = await engineCall<{ defaultModel: EngineModelChoice | null }>("models", "preferences");
  return defaultModel && `${providerOfEngineAccount(defaultModel.account)}/${defaultModel.model}`;
}

/** Set the default model, or clear it with null. Every open list then reads it again. */
export async function setDefaultModel(value: string | null): Promise<void> {
  if (value) await engineCall("models", "setDefault", await engineModelChoice(value));
  else await engineCall("models", "setDefault");
  window.dispatchEvent(new Event(DEFAULT_MODEL_EVENT));
}
