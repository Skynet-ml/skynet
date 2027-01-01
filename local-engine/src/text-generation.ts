/** The texts that T3 writes: chat titles, branch names, commit messages and pull request texts. Which model, by which rules, and the user's own model APIs. */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { id, isSecretReference, isProviderTextGenerationCapable, nextTextGeneratorId, secretForUrlOrSaved, WS_METHODS, type RpcInput, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type ProjectRules, type TextGenerationApi, type TextGeneratorInfo, type TextGeneratorInput, type TextRules } from "./types.ts";
import { requireModel, rulesToT3, toRules } from "./writing-rules.ts";

type Settings = RpcSuccess<typeof WS_METHODS.serverGetSettings>;
type Generator = Settings["textGenerators"][keyof Settings["textGenerators"]];
type GeneratorId = RpcInput<typeof WS_METHODS.serverListTextGeneratorModels>["id"];

const RULES: ReadonlyArray<keyof ProjectRules> = ["titleInstructions", "commitModel", "commitStyle", "branchMode", "branchPrefix", "branchInstructions", "autoPull", "removeAgentCredits"];
const MAX_NAME = 64;
const MAX_KEY = 4096;

const toTextRules = (settings: Settings): TextRules => {
  const { titleInstructions, commitModel, commitStyle, branchMode, branchPrefix, branchInstructions, autoPull, removeAgentCredits } = toRules(settings);
  return { titleInstructions, commitModel, commitStyle, branchMode, branchPrefix, branchInstructions, autoPull, removeAgentCredits };
};

function requireGenerator({ name, kind, url, key }: TextGeneratorInput) {
  const label = typeof name === "string" ? name.trim() : "";
  if (label.length > MAX_NAME) throw new LocalChatError("invalid", `The name has ${MAX_NAME} characters or less.`);
  if (kind !== "openaiCompatible" && kind !== "anthropic") throw new LocalChatError("invalid", "The kind is openaiCompatible or anthropic.");
  const parsed = typeof url === "string" && url.length <= 2048 ? URL.parse(url.trim()) : null;
  if (!parsed || !/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new LocalChatError("invalid", "The address is an http or https address without a sign-in, a query or a fragment.");
  }
  if (key !== undefined && !isSecretReference(key) && (typeof key !== "string" || key.length > MAX_KEY)) throw new LocalChatError("invalid", "The key is a text.");
  return { ...(label ? { label } : {}), kind, baseUrl: url.trim(), key: isSecretReference(key) ? key : (key?.trim() ?? "") };
}

export function createTextGeneration({ connection }: Context): TextGenerationApi {
  const settings = () => connection.call(WS_METHODS.serverGetSettings, {});
  const update = (entry: Record<string, unknown>) =>
    connection.call(WS_METHODS.serverUpdateSettings, { patch: { textGenerators: entry as never } });

  function find(all: Settings["textGenerators"], generator: string): Generator {
    const found = Object.hasOwn(all, generator) ? all[generator as keyof typeof all] : undefined;
    if (!found) throw new LocalChatError("not_found", "This model API is not in the settings.");
    return found;
  }

  const toInfos = ({ textGenerators }: Settings): Promise<readonly TextGeneratorInfo[]> =>
    Promise.all(
      Object.entries(textGenerators).map(async ([key, { label, kind, baseUrl, apiKey, enabled }]) => {
        // An API that does not answer must not hide the others, nor the row with which the user repairs it.
        const listed = enabled ? await connection.call(WS_METHODS.serverListTextGeneratorModels, { id: id<GeneratorId>(key) }).catch(() => null) : { models: [] };
        return {
          id: key,
          name: label ?? null,
          kind,
          url: baseUrl,
          hasKey: apiKey !== "",
          enabled,
          models: (listed?.models ?? []).map(({ id: model, name }) => ({ id: model, name })),
          failed: listed === null,
        };
      }),
    );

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
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { textGenerationModelSelection: toModelSelection(requireModel(model)) } });
    },

    rules: async () => toTextRules(await settings()),

    changeRules: async (change) =>
      toTextRules(await connection.call(WS_METHODS.serverUpdateSettings, { patch: rulesToT3(change, RULES) })),

    generators: async () => toInfos(await settings()),

    async saveGenerator(input) {
      const { key, ...wanted } = requireGenerator(input);
      const { providers, settings: current } = await connection.call(WS_METHODS.serverGetConfig, {});
      const saved = input.id === undefined ? null : find(current.textGenerators, input.id);
      const generator = input.id === undefined ? nextTextGeneratorId(wanted.kind === "anthropic" ? "anthropic" : "text", current, providers) : id<GeneratorId>(input.id);
      const next = {
        ...wanted,
        // T3 sends a stored key only to the address that it was stored for.
        apiKey: secretForUrlOrSaved(saved && { url: saved.baseUrl, secret: saved.apiKey }, wanted.baseUrl, key).value,
        enabled: saved?.enabled ?? true,
      };
      await connection.call(WS_METHODS.serverListTextGeneratorModels, { id: generator, config: next });
      return toInfos(await update({ [generator]: saved ? { update: next } : next }));
    },

    async setGeneratorEnabled(generator, enabled) {
      const saved = find((await settings()).textGenerators, generator);
      return toInfos(await update({ [generator]: { update: { ...saved, enabled } } }));
    },

    async removeGenerator(generator) {
      find((await settings()).textGenerators, generator);
      return toInfos(await update({ [generator]: null }));
    },

    async testGenerator(generator) {
      find((await settings()).textGenerators, generator);
      const { testedModel } = await connection.call(WS_METHODS.serverListTextGeneratorModels, { id: id<GeneratorId>(generator), test: true });
      if (testedModel === undefined) throw new LocalChatError("refused", "No model answered.");
      return testedModel;
    },
  };
}
