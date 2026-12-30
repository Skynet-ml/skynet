/** T3's own hold on the computer's sleep while a chat works. T3 follows a change at once. */
import type { Context } from "./context.ts";
import { WS_METHODS } from "./t3.ts";
import { LocalChatError, type KeepAwakeApi } from "./types.ts";

export function createKeepAwake({ connection }: Context): KeepAwakeApi {
  return {
    async set(on) {
      if (typeof on !== "boolean") throw new LocalChatError("invalid", "The switch is on or off.");
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { keepAwakeWhileAgentsWork: on } });
    },
  };
}
