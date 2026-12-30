/** T3's settings for every chat: the mode of a chat that names none, and when T3 compacts a chat by itself. */
import type { Context } from "./context.ts";
import { requirePermissionMode } from "./ids.ts";
import { globalIdleCompaction, idleCompactionPatch, IDLE_COMPACTION_MODES, WS_METHODS } from "./t3.ts";
import { type ChatSettings, type ChatSettingsApi, LocalChatError } from "./types.ts";

export function createChatSettings({ connection }: Context): ChatSettingsApi {
  const read = () => connection.call(WS_METHODS.serverGetSettings, {});
  const toSettings = (settings: Awaited<ReturnType<typeof read>>): ChatSettings => ({
    permissionMode: settings.defaultRuntimeMode,
    idleCompaction: globalIdleCompaction(settings),
    backgroundCompaction: settings.backgroundCompactionEnabled,
  });
  return {
    get: async () => toSettings(await read()),

    async change({ permissionMode, idleCompaction, backgroundCompaction }) {
      if (idleCompaction !== undefined && !IDLE_COMPACTION_MODES.some(({ value }) => value === idleCompaction)) {
        throw new LocalChatError("invalid", `Unknown idle compaction ${JSON.stringify(idleCompaction)}.`);
      }
      if (backgroundCompaction !== undefined && typeof backgroundCompaction !== "boolean") {
        throw new LocalChatError("invalid", "backgroundCompaction is true or false.");
      }
      const patch = {
        ...(permissionMode !== undefined ? { defaultRuntimeMode: requirePermissionMode(permissionMode) } : {}),
        ...(idleCompaction !== undefined ? idleCompactionPatch(await read(), idleCompaction) : {}),
        ...(backgroundCompaction !== undefined ? { backgroundCompactionEnabled: backgroundCompaction } : {}),
      };
      return toSettings(await connection.call(WS_METHODS.serverUpdateSettings, { patch }));
    },
  };
}
