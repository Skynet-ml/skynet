/** T3's settings for every chat: the mode of a chat that names none, how answers stream, when T3 compacts a chat by itself, what a restart does, and the reports of agents. */
import type { Context } from "./context.ts";
import { requirePermissionMode } from "./ids.ts";
import { globalIdleCompaction, idleCompactionPatch, IDLE_COMPACTION_MODES, WS_METHODS } from "./t3.ts";
import { type ChatSettings, type ChatSettingsApi, LocalChatError } from "./types.ts";

const RESPONSE_STREAMING: readonly ChatSettings["responseStreaming"][] = ["turn", "paragraph"];
const AGENT_REPORTS: readonly ChatSettings["agentReports"][] = ["off", "on-request", "auto"];

export function createChatSettings({ connection }: Context): ChatSettingsApi {
  const read = () => connection.call(WS_METHODS.serverGetSettings, {});
  const toSettings = (settings: Awaited<ReturnType<typeof read>>): ChatSettings => ({
    permissionMode: settings.defaultRuntimeMode,
    idleCompaction: globalIdleCompaction(settings),
    backgroundCompaction: settings.backgroundCompactionEnabled,
    responseStreaming: settings.responseStreamingMode,
    continueAfterRestart: settings.continueThreadsAfterServerUpdate,
    agentReports: settings.agentFeedback.mode,
  });
  return {
    get: async () => toSettings(await read()),

    async change({ permissionMode, idleCompaction, backgroundCompaction, responseStreaming, continueAfterRestart, agentReports }) {
      if (idleCompaction !== undefined && !IDLE_COMPACTION_MODES.some(({ value }) => value === idleCompaction)) {
        throw new LocalChatError("invalid", `Unknown idle compaction ${JSON.stringify(idleCompaction)}.`);
      }
      if (backgroundCompaction !== undefined && typeof backgroundCompaction !== "boolean") {
        throw new LocalChatError("invalid", "backgroundCompaction is true or false.");
      }
      if (responseStreaming !== undefined && !RESPONSE_STREAMING.includes(responseStreaming)) {
        throw new LocalChatError("invalid", `Unknown response streaming ${JSON.stringify(responseStreaming)}.`);
      }
      if (continueAfterRestart !== undefined && typeof continueAfterRestart !== "boolean") {
        throw new LocalChatError("invalid", "continueAfterRestart is true or false.");
      }
      if (agentReports !== undefined && !AGENT_REPORTS.includes(agentReports)) {
        throw new LocalChatError("invalid", `Unknown agent reports ${JSON.stringify(agentReports)}.`);
      }
      const patch = {
        ...(permissionMode !== undefined ? { defaultRuntimeMode: requirePermissionMode(permissionMode) } : {}),
        ...(idleCompaction !== undefined ? idleCompactionPatch(await read(), idleCompaction) : {}),
        ...(backgroundCompaction !== undefined ? { backgroundCompactionEnabled: backgroundCompaction } : {}),
        ...(responseStreaming !== undefined ? { responseStreamingMode: responseStreaming } : {}),
        ...(continueAfterRestart !== undefined ? { continueThreadsAfterServerUpdate: continueAfterRestart } : {}),
        ...(agentReports !== undefined ? { agentFeedback: { mode: agentReports } } : {}),
      };
      return toSettings(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },
  };
}
