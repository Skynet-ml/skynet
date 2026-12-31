/** What the organization of this computer locked in T3's settings. T3 reads the policy file; the adapter only passes on its summary. */
import type { Context } from "./context.ts";
import { WS_METHODS, type ServerConfig } from "./t3.ts";
import { LocalChatError, type ManagedPolicyApi, type ManagedPolicyLimits, type ManagedPolicySummary } from "./types.ts";

const WAIT_MS = 5_000;

type T3Limits = NonNullable<ServerConfig["managedPolicy"]>["limits"];

/** Only plain values of the top level: an account or an MCP server can hold secrets. */
function plainValues(settings: object, locked: ReadonlyArray<string>): ManagedPolicySummary["values"] {
  const plain = Object.entries(settings).filter(([key, value]) => locked.includes(key) && (value === null || typeof value !== "object"));
  return Object.fromEntries(plain);
}

const SWITCHES = ["telemetry", "webhookTasks", "browserCookieImport", "previewTunnel", "worktreeLayoutCommands", "linkedEnvironments", "mcpGateway", "connect"] as const;

/** The limits that a screen can show. T3 enforces each of them itself. */
function shownLimits(limits: T3Limits): ManagedPolicyLimits {
  if (!limits) return {};
  const { maxRuntimeMode, providers } = limits;
  return {
    ...(maxRuntimeMode ? { maxRuntimeMode } : {}),
    ...Object.fromEntries(SWITCHES.flatMap((key) => (limits[key] === undefined ? [] : [[key, limits[key]]]))),
    ...(providers?.allowedDrivers ? { allowedDrivers: [...providers.allowedDrivers] } : {}),
    ...(providers?.lockedInstanceFields ? { lockedInstanceFields: providers.lockedInstanceFields } : {}),
  };
}

export function createManagedPolicy({ connection }: Pick<Context, "connection">, waitMs = WAIT_MS): ManagedPolicyApi {
  return {
    async get() {
      let stop = () => {};
      let timer: NodeJS.Timeout | undefined;
      try {
        return await new Promise((resolve, reject) => {
          // No answer is not the answer "no policy": the screen must not call a locked row free.
          timer = setTimeout(() => reject(new LocalChatError("disconnected", "T3 did not send its settings in time.")), waitMs);
          stop = connection.subscribe(
            WS_METHODS.subscribeServerConfig,
            () => ({}),
            (event) => {
              if (event.type !== "snapshot") return;
              const policy = event.config.managedPolicy;
              resolve(
                policy
                  ? {
                      organization: policy.organization,
                      ...(policy.supportUrl ? { supportUrl: policy.supportUrl } : {}),
                      lockedSettings: [...policy.lockedSettings],
                      values: plainValues(event.config.settings, policy.lockedSettings),
                      limits: shownLimits(policy.limits),
                    }
                  : null,
              );
            },
            reject,
          );
        });
      } finally {
        clearTimeout(timer);
        stop();
      }
    },
  };
}
