/** A model pick that the user saved before T3 ran the chats still means the same model. */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { withLegacyUltracodeEffort, WS_METHODS, type ServerProvider } from "./t3.ts";
import type { ModelChoice, ThreadsApi, TurnsApi } from "./types.ts";

const LONG_CONTEXT = "[1m]";

/**
 * T3 has the 1M context as an option and not in the model's name, and Claude's `ultracode` as a switch beside
 * the effort. A pick that no model of the account matches stays as it is, so T3 gives its own error.
 */
export function resolvePick(models: ServerProvider["models"], pick: ModelChoice): ModelChoice {
  let choice = pick;
  let model = models.find((entry) => entry.slug === pick.model);
  if (!model && pick.model.endsWith(LONG_CONTEXT)) {
    const slug = pick.model.slice(0, -LONG_CONTEXT.length);
    model = models.find((entry) => entry.slug === slug);
    if (!model) return pick;
    const long = model.capabilities?.optionDescriptors?.some(
      (option) => option.id === "contextWindow" && option.type === "select" && option.options.some((entry) => entry.id === "1m"),
    );
    choice = { ...pick, model: slug, ...(long ? { options: { ...pick.options, contextWindow: "1m" } } : {}) };
  }
  const selection = toModelSelection(choice);
  const options = withLegacyUltracodeEffort(model?.capabilities?.optionDescriptors, selection.options);
  return !options || options === selection.options ? choice : fromModelSelection({ ...selection, options });
}

export function withSavedPicks(
  { connection }: Context,
  { threads, turns }: { readonly threads: ThreadsApi; readonly turns: TurnsApi },
): { readonly threads: ThreadsApi; readonly turns: TurnsApi } {
  const resolve = async (pick: ModelChoice): Promise<ModelChoice> => {
    if (!pick.model.endsWith(LONG_CONTEXT) && pick.options?.["effort"] !== "ultracode") return pick;
    const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
    return resolvePick(providers.find((entry) => entry.instanceId === pick.account)?.models ?? [], pick);
  };
  return {
    threads: { ...threads, create: async (input) => threads.create({ ...input, model: await resolve(input.model) }) },
    turns: { ...turns, setModel: async (chatId, model) => turns.setModel(chatId, await resolve(model)) },
  };
}
