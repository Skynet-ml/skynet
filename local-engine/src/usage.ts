/** Usage limits and context size. */
import type { Context } from "./context.ts";
import { deriveLatestContextWindowSnapshot, id, keptProviderTurns, latestProviderTurnTokenUsage, ORCHESTRATION, WS_METHODS } from "./t3.ts";
import type { UsageApi } from "./types.ts";

export function createUsage({ connection }: Context): UsageApi {
  return {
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
  };
}
