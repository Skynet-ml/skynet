/** T3's own hold on the computer's sleep while a chat works, and how much it does in the background. T3 follows a change at once. */
import type { Context } from "./context.ts";
import {
  DateTime,
  Duration,
  WS_METHODS,
  hostPressureCulprit,
  hostPressureRanking,
  hostPressureWarningKinds,
  resolveServerBackgroundActivitySettings,
  type HostPressure,
  type RpcSuccess,
} from "./t3.ts";
import { LocalChatError, type BackgroundActivity, type HostLoad, type KeepAwakeApi } from "./types.ts";

function toActivity(settings: RpcSuccess<typeof WS_METHODS.serverGetSettings>): BackgroundActivity {
  // An older T3 kept these values in other settings. T3's resolver reads both.
  const now = resolveServerBackgroundActivitySettings(settings);
  return {
    level: settings.backgroundActivity.profile === "custom" ? "custom" : now.profile,
    policy: now.profile,
    gitFetchSeconds: Duration.toSeconds(now.automaticGitFetchInterval),
    accountCheckSeconds: Duration.toSeconds(now.providerHealthRefreshInterval),
    powerCheckSeconds: Duration.toSeconds(now.hostPowerMonitorActiveInterval),
    idlePowerCheckSeconds: Duration.toSeconds(now.hostPowerMonitorIdleInterval),
    pauseWhenLocked: now.pauseWhenHostLocked,
    pauseOnLowPower: now.pauseWhenHostLowPower,
    pauseOnClientLowPower: now.pauseWhenClientLowPower,
    pauseOnBattery: now.pauseWhenOnBattery,
  };
}

export function toLoad(pressure: HostPressure): HostLoad | null {
  const problems = hostPressureWarningKinds(pressure).map((kind) => ({
    kind,
    since: (kind === "memory" ? pressure.macOSMemory?.since : undefined) ?? pressure.severeSince?.[kind] ?? null,
  }));
  const heavyChats = pressure.heaviestAgents.flatMap(({ threadId }) => (threadId && hostPressureCulprit(pressure, threadId) ? [threadId] : []));
  if (problems.length === 0 && heavyChats.length === 0) return null;
  return {
    problems,
    diskFreeBytes: pressure.diskFreeBytes,
    agentsMemoryBytes: pressure.macOSMemory?.agentBytes ?? null,
    rankedBy: hostPressureRanking(pressure),
    agents: pressure.heaviestAgents.map(({ threadId, ...agent }) => ({ chatId: threadId, ...agent })),
    heavyChats,
  };
}

export function createKeepAwake(context: Context): KeepAwakeApi {
  const { connection } = context;
  return {
    async set(on) {
      if (typeof on !== "boolean") throw new LocalChatError("invalid", "The switch is on or off.");
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { keepAwakeWhileAgentsWork: on } });
    },

    async activity() {
      return toActivity(await connection.call(WS_METHODS.serverGetSettings, {}));
    },

    async setActivity(choice) {
      const backgroundActivity =
        choice.level === "custom"
          ? {
              schemaVersion: 1 as const,
              profile: "custom" as const,
              baseProfile: choice.policy,
              overrides: {
                automaticGitFetchInterval: Duration.seconds(choice.gitFetchSeconds),
                providerHealthRefreshInterval: Duration.seconds(choice.accountCheckSeconds),
                hostPowerMonitorActiveInterval: Duration.seconds(choice.powerCheckSeconds),
                hostPowerMonitorIdleInterval: Duration.seconds(choice.idlePowerCheckSeconds),
                pauseWhenHostLocked: choice.pauseWhenLocked,
                pauseWhenHostLowPower: choice.pauseOnLowPower,
                pauseWhenClientLowPower: choice.pauseOnClientLowPower,
                pauseWhenOnBattery: choice.pauseOnBattery,
              },
            }
          : { schemaVersion: 1 as const, profile: choice.level, overrides: {} };
      return toActivity(await connection.call(WS_METHODS.serverUpdateSettings, { patch: { backgroundActivity } }));
    },

    async seen({ window, visible, focused, active, lowPower }) {
      await connection.call(WS_METHODS.serverReportClientActivity, {
        clientId: window,
        clientKind: "web",
        visible,
        focused,
        recentlyInteracted: active,
        ...(lowPower === undefined ? {} : { lowPowerMode: lowPower ? ("true" as const) : ("false" as const) }),
        scopes: [
          { type: "provider-status" },
          ...[...(context.watchedFolders?.keys() ?? [])].map((cwd) => ({ type: "vcs-status" as const, cwd })),
        ],
        ttlMs: 120_000,
        observedAt: DateTime.nowUnsafe(),
      });
    },

    async lastFreeze() {
      const { lastEventLoopStall: stall } = await connection.call(WS_METHODS.serverGetConfig, {});
      if (stall === undefined) return null;
      const { detectedAt, durationMs, loadAverage, cpuCount } = stall;
      return {
        at: detectedAt,
        seconds: Math.round(durationMs / 1000),
        load: loadAverage !== undefined && loadAverage > cpuCount ? Math.round(loadAverage) : null,
        cores: cpuCount,
      };
    },

    async load() {
      const { hostPressure } = await connection.call(WS_METHODS.serverGetConfig, {});
      return hostPressure ? toLoad(hostPressure) : null;
    },
  };
}
