/** The model that writes chat titles, commit messages and pull request texts. T3 has one for all of them. */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { isProviderTextGenerationCapable, WS_METHODS } from "./t3.ts";
import { LocalChatError, type TextGenerationApi } from "./types.ts";

export function createTextGeneration({ connection }: Context): TextGenerationApi {
  return {
    async get() {
      const { providers, settings } = await connection.call(WS_METHODS.serverGetConfig, {});
      return {
        model: fromModelSelection(settings.textGenerationModelSelection),
        choices: providers.filter(isProviderTextGenerationCapable).map((provider) => ({
          account: provider.instanceId,
          models: provider.models.filter((model) => model.supportsTextGeneration !== false).map((model) => model.slug),
        })),
      };
    },

    async set(model) {
      if (typeof model?.account !== "string" || !model.account || typeof model.model !== "string" || !model.model) {
        throw new LocalChatError("invalid", "The model needs an account and a model id.");
      }
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { textGenerationModelSelection: toModelSelection(model) } });
    },
  };
}
