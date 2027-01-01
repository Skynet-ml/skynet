/** Usage limits, context size, and the own prices and model names of the user. */
import type { Context } from "./context.ts";
import { deriveLatestContextWindowSnapshot, id, keptProviderTurns, latestProviderTurnTokenUsage, ORCHESTRATION, WS_METHODS, type RpcSuccess } from "./t3.ts";
import { LocalChatError, type UsageApi, type UsagePrices, type UsagePricing } from "./types.ts";

function modelName(value: string): string {
  const name = value.trim();
  if (name === "") throw new LocalChatError("invalid", "The model has no name.");
  return name;
}

function toPrices({ usagePriceOverrides, usageModelAliases }: RpcSuccess<typeof WS_METHODS.serverGetSettings>): UsagePrices {
  return {
    prices: Object.entries(usagePriceOverrides).map(([model, price]) => ({
      model,
      input: price.inputCostPerMillionTokens,
      output: price.outputCostPerMillionTokens,
      cacheRead: price.cacheReadCostPerMillionTokens ?? null,
      cacheWrite: price.cacheWriteCostPerMillionTokens ?? null,
    })),
    names: Object.entries(usageModelAliases).map(([model, countAs]) => ({ model, countAs })),
  };
}

const toPricing = ({ status, fetchedAt, knownModels }: RpcSuccess<typeof WS_METHODS.serverRefreshUsageRates>): UsagePricing => ({
  status,
  fetchedAt: fetchedAt ?? null,
  knownModels,
});

export function createUsage({ connection }: Context): UsageApi {
  return {
    async summary({ sinceDay, untilDay, timeZone, resolution, sinceTime, untilTime }) {
      // T3's server leaves its own model filter to the client, which sends it with each request.
      const { usageModelFilter } = await connection.call(WS_METHODS.serverGetSettings, {});
      const summary = await connection.call(WS_METHODS.serverGetUsageSummary, {
        sinceDay: id(sinceDay),
        untilDay: id(untilDay),
        timeZone,
        awaitRefresh: true,
        ...(resolution === undefined ? {} : { resolution }),
        ...(sinceTime === undefined ? {} : { sinceTime }),
        ...(untilTime === undefined ? {} : { untilTime }),
        ...(usageModelFilter === undefined ? {} : { modelFilter: usageModelFilter }),
      });
      return {
        buckets: summary.buckets.map((bucket) => ({
          day: bucket.day,
          hourStart: bucket.hourStart ?? null,
          provider: bucket.provider,
          model: bucket.model,
          totals: bucket.totals,
          costUsd: bucket.costUsd,
          cacheSavingsUsd: bucket.cacheSavingsUsd,
          categoryCostUsd: bucket.categoryCostUsd ?? null,
          fastCostUsd: bucket.fastCostUsd ?? 0,
          ultrafastCostUsd: bucket.ultrafastCostUsd ?? 0,
          speedPremiumUsd: bucket.speedPremiumUsd ?? 0,
          costSource: bucket.costSource,
          records: bucket.records,
          unpricedRecords: bucket.unpricedRecords,
          unpricedTokens: bucket.unpricedTokens ?? 0,
          sessions: bucket.sessions,
        })),
        sources: summary.sources.map(({ fingerprint, status, scannedFiles, malformedRecords, distinctSessions }) => ({
          provider: fingerprint.provider,
          status,
          scannedFiles,
          malformedRecords,
          sessions: distinctSessions,
        })),
        pricing: toPricing(summary.pricing),
        accessRequests: (summary.accessRequests ?? []).map(({ instanceId, driver, paths }) => ({ account: instanceId, driver, folders: paths })),
      };
    },

    async refreshRates() {
      return toPricing(await connection.call(WS_METHODS.serverRefreshUsageRates, {}));
    },

    async limits() {
      const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
      return providers.flatMap((provider) =>
        (provider.usageLimits?.windows ?? []).map((window) => ({
          account: provider.instanceId,
          kind: window.kind,
          label: window.label,
          modelIds: window.modelIds ?? null,
          usedPercent: window.usedPercent,
          resetsAt: window.resetsAt ?? null,
        })),
      );
    },

    async accounts() {
      const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
      return providers.flatMap(({ instanceId, usageLimits }) =>
        usageLimits
          ? [
              {
                account: instanceId,
                access: usageLimits.usageAccessDenied ? "denied" : usageLimits.needsUsageAccess ? "ask" : "allowed",
                unavailable: usageLimits.unavailable?.message ?? null,
                resetCredits: usageLimits.resetCredits?.availableCount ?? 0,
                nextCreditId: usageLimits.resetCredits?.nextCreditId ?? null,
                creditExpiresAt: usageLimits.resetCredits?.nextExpiresAt ?? null,
                resetOptions: (usageLimits.resetCredits?.options ?? []).map(({ creditId, label, availableCount, expiresAt }) => ({
                  creditId,
                  label,
                  count: availableCount,
                  expiresAt: expiresAt ?? null,
                })),
              } as const,
            ]
          : [],
      );
    },

    async redeemReset(account, creditId) {
      const { outcome, warning } = await connection.call(WS_METHODS.providerConsumeResetCredit, {
        instanceId: id(account),
        ...(creditId == null ? {} : { creditId: id(creditId) }),
      });
      return { outcome, warning: warning ?? null };
    },

    async context(chatId) {
      const projection = await connection.call(ORCHESTRATION.getThreadProjection, { threadId: id<never>(chatId) });
      const providerThread = projection.providerThreads.find((thread) => thread.id === projection.thread.activeProviderThreadId) ?? null;
      const live = latestProviderTurnTokenUsage(keptProviderTurns(projection), projection, providerThread);
      const latest = deriveLatestContextWindowSnapshot(projection.visibleTurnItems, live, providerThread);
      return { usedTokens: latest?.usedTokens ?? null, contextWindow: latest?.maxTokens ?? null };
    },

    async prices() {
      return toPrices(await connection.call(WS_METHODS.serverGetSettings, {}));
    },

    async setPrice({ model, price }) {
      const name = modelName(model);
      const patch = {
        usagePriceOverrides: {
          [name]: price && {
            inputCostPerMillionTokens: price.input,
            outputCostPerMillionTokens: price.output,
            ...(price.cacheRead == null ? {} : { cacheReadCostPerMillionTokens: price.cacheRead }),
            ...(price.cacheWrite == null ? {} : { cacheWriteCostPerMillionTokens: price.cacheWrite }),
          },
        },
      };
      return toPrices(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },

    async setName({ model, countAs }) {
      const name = modelName(model);
      const target = countAs === null ? null : modelName(countAs);
      if (target === name) throw new LocalChatError("invalid", "A model cannot count as itself.");
      return toPrices(await connection.call(WS_METHODS.serverUpdateSettings, { patch: { usageModelAliases: { [name]: target } } }));
    },
  };
}
