/** Models of each CLI account, and what the CLI can do. */
import type { Context } from "./context.ts";
import { fromModelSelection, toModelSelection } from "./ids.ts";
import { hasPlanMode } from "./plan-mode.ts";
import { id, resolveNewThreadModelSelection, resolveProjectSettings, WS_METHODS, type ServerProvider } from "./t3.ts";
import { LocalChatError, type CliInfo, type ModelInfo, type ModelsApi } from "./types.ts";

type Capabilities = Pick<CliInfo, "steer" | "images" | "replySuggestions">;

/**
 * T3 sends these facts only for a session that runs (`ChatSnapshot.steer`), so before that they come from its
 * adapters: `supportsActiveSteering`, `supportsImagePrompts` and `prompt_suggestion.updated`. Check them again
 * after each T3 update. `null`: the CLI says it when a session starts. T3's shared ACP adapter passes on the
 * suggestions that such a CLI sends.
 */
const CAPABILITIES: Readonly<Record<string, Capabilities>> = {
  claudeAgent: { steer: true, images: true, replySuggestions: true },
  codex: { steer: true, images: true, replySuggestions: true },
  githubCopilot: { steer: true, images: true, replySuggestions: false },
  opencode: { steer: true, images: true, replySuggestions: false },
  cursor: { steer: true, images: true, replySuggestions: false },
  muse: { steer: true, images: true, replySuggestions: false },
  pi: { steer: true, images: true, replySuggestions: true },
  kiro: { steer: true, images: null, replySuggestions: null },
  antigravity: { steer: null, images: true, replySuggestions: null },
  fx: { steer: null, images: null, replySuggestions: null },
  acpRegistry: { steer: null, images: null, replySuggestions: null },
};
/**
 * T3's rule for a model name in usage data (`listsVendorModels` in its `ProviderDimensions.ts`, not exported): only
 * a complete list from the vendor itself is public. Behind a gateway, a cloud or an own address the owner picks the names.
 */
const VENDOR_SIGN_INS: Readonly<Record<string, (type: string | undefined) => boolean>> = {
  cursor: () => true, grok: () => true, kiro: () => true, muse: () => true,
  antigravity: (type) => type === "oauth-personal" || type === "gemini-api-key",
  codex: (type) => type === "chatgpt" || type === "apiKey",
  claudeAgent: (type) => type !== undefined && type !== "bedrock" && type !== "cloudProvider",
};

function hasPublicModels({ driver, auth, status, modelsIncomplete }: ServerProvider): boolean {
  return status === "ready" && modelsIncomplete !== true && auth.endpoint === undefined && auth.endpointUnknown !== true
    && auth.type !== "customEndpoint" && Object.hasOwn(VENDOR_SIGN_INS, driver) && VENDOR_SIGN_INS[driver]!(auth.type);
}

const UNKNOWN: Capabilities = { steer: null, images: null, replySuggestions: null };

export function toModel(model: ServerProvider["models"][number]): ModelInfo {
  return {
    id: model.slug,
    name: model.name,
    isDefault: model.isDefault === true,
    ...(model.subProvider === undefined ? {} : { service: model.subProvider }),
    ...(model.supportsAudioInput === true ? { acceptsAudio: true } : {}),
    options: (model.capabilities?.optionDescriptors ?? []).map((option) => ({
      id: option.id,
      label: option.label,
      type: option.type,
      choices: option.type === "select" ? option.options.map((choice) => ({ id: choice.id, label: choice.label, isDefault: choice.isDefault === true })) : [],
      ...(option.currentValue === undefined ? {} : { current: option.currentValue }),
      ...(option.role === undefined ? {} : { role: option.role }),
    })),
  };
}

export function createModels({ connection, shell }: Pick<Context, "connection" | "shell">): ModelsApi {
  const providers = async () => (await connection.call(WS_METHODS.serverGetConfig, {})).providers;
  return {
    async list(account) {
      const provider = (await providers()).find((entry) => entry.instanceId === account);
      if (!provider) throw new LocalChatError("not_found", `There is no account ${account}.`);
      return provider.models.map(toModel);
    },
    async listClis() {
      return (await providers()).map((provider) => ({
        account: provider.instanceId,
        driver: provider.driver,
        name: provider.displayName ?? provider.instanceId,
        enabled: provider.enabled,
        installed: provider.installed,
        ...(CAPABILITIES[provider.driver] ?? UNKNOWN),
        planMode: hasPlanMode(provider),
        continuation: provider.continuation?.groupKey ?? null,
        services: (provider.subProviders ?? []).map(({ name, unavailableReason }) => ({ name, unavailable: unavailableReason ?? null })),
        needsUpdate: (provider.updateRequiredModels ?? []).map(({ slug, name, minVersion }) => ({ id: slug, name, minVersion })),
        models: provider.models.map(toModel),
      }));
    },
    async publicName(account, model) {
      const all = await providers();
      const driver = all.find((entry) => entry.instanceId === account)?.driver;
      // The settings file can name any driver, so an unknown one is private too.
      if (driver === undefined || !Object.hasOwn(CAPABILITIES, driver)) return "custom:unknown";
      const leaf = model.slice(model.lastIndexOf("/") + 1);
      const wanted = [model, leaf, leaf.replace(/-\d{8}$/u, ""), leaf.replace(/-(?:minimal|low|medium|high|xhigh|max)$/u, "")];
      const match = all.filter((entry) => entry.driver === driver && hasPublicModels(entry)).flatMap((entry) => entry.models)
        .find((entry) => !entry.isCustom && [entry.slug, ...(entry.aliases ?? [])].some((name) => wanted.includes(name)));
      return match?.slug ?? `custom:${driver}`;
    },
    async preferences() {
      const { favorites, defaultModelSelection, fallbackModelSelection } = await connection.call(WS_METHODS.serverGetSettings, {});
      return {
        favorites: (favorites ?? []).map(({ provider, model }) => ({ account: provider, model })),
        defaultModel: defaultModelSelection && fromModelSelection(defaultModelSelection),
        fallbackModel: fallbackModelSelection && fromModelSelection(fallbackModelSelection),
      };
    },
    async setFavorite(account, model, favorite) {
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { setModelFavorites: [{ provider: id(account), model, favorite }] } });
    },
    async lists() {
      const { favorites, providerModelPreferences } = await connection.call(WS_METHODS.serverGetSettings, {});
      return {
        favorites: favorites?.map(({ provider, model }) => ({ account: provider, model })) ?? null,
        accounts: providerModelPreferences
          ? Object.entries(providerModelPreferences).map(([account, { hiddenModels, modelOrder }]) => ({ account, hidden: hiddenModels, order: modelOrder }))
          : null,
      };
    },
    async setLists(account, { favorites, hidden, order }) {
      const provider = id<never>(account);
      const now = await connection.call(WS_METHODS.serverGetSettings, {});
      // T3 changes one model at a time, so that two clients do not undo each other.
      const changes = (old: readonly string[], next: readonly string[]) => [
        ...old.filter((model) => !next.includes(model)).map((model) => ({ provider, model, on: false })),
        ...next.filter((model) => !old.includes(model)).map((model) => ({ provider, model, on: true })),
      ];
      const starred = (now.favorites ?? []).filter((favorite) => favorite.provider === account).map(({ model }) => model);
      const patch = {
        ...(favorites ? { setModelFavorites: changes(starred, favorites).map(({ on, ...model }) => ({ ...model, favorite: on })) } : {}),
        ...(hidden ? { setModelsHidden: changes(now.providerModelPreferences?.[provider]?.hiddenModels ?? [], hidden).map(({ on, ...model }) => ({ ...model, hidden: on })) } : {}),
        ...(order ? { setProviderModelOrder: { provider, modelOrder: order } } : {}),
      };
      await connection.call(WS_METHODS.serverUpdateSettings, { patch });
    },
    async copyLists(lists) {
      const favorites = lists.flatMap(({ account, favorites: models }) => models.map((model) => ({ provider: id<never>(account), model })));
      const preferences = lists.filter(({ hidden, order }) => hidden.length > 0 || order.length > 0);
      // An empty list would count as the user's choice and stop a later copy (`serverSettings.ts:865`).
      const migrateModelPreferences = {
        ...(favorites.length > 0 ? { favorites } : {}),
        ...(preferences.length > 0
          ? { providerModelPreferences: Object.fromEntries(preferences.map(({ account, hidden, order }) => [account, { hiddenModels: hidden, modelOrder: order }])) }
          : {}),
      };
      if (Object.keys(migrateModelPreferences).length === 0) return;
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { migrateModelPreferences } });
    },
    async setDefault(model) {
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { defaultModelSelection: model ? toModelSelection(model) : null } });
    },
    async setFallback(model) {
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { fallbackModelSelection: model ? toModelSelection(model) : null } });
    },
    async forNewChat(folder) {
      const { providers: all, settings: general } = await connection.call(WS_METHODS.serverGetConfig, {});
      await shell.ready();
      const projectId = folder ? shell.projectIdForFolder(folder.replace(/(?<=.)\/+$/, "")) : undefined;
      const settings = projectId === undefined ? general : resolveProjectSettings(general, id<never>(projectId)).settings;
      const { selection, fallback } = resolveNewThreadModelSelection({
        defaultSelection: settings.defaultModelSelection,
        fallbackSelection: settings.fallbackModelSelection,
        providers: all,
        now: Date.now(),
        settings,
        projectId: projectId === undefined ? null : id(projectId),
      });
      return { model: selection && fromModelSelection(selection), usedUp: fallback && { account: fallback.provider.instanceId, resetsAt: fallback.resetsAt } };
    },
  };
}
