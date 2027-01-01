/** T3's own help with a problem: it writes a playbook with facts about this computer, and a chat of the user then follows it. */
import type { Context } from "./context.ts";
import { WS_METHODS, id } from "./t3.ts";
import { LocalChatError, type TriageApi } from "./types.ts";

export function createTriage({ connection }: Pick<Context, "connection">): TriageApi {
  return {
    async prepare(client) {
      const fact = (value: unknown) => {
        if (typeof value !== "string" || !value.trim() || value.length > 100) throw new LocalChatError("invalid", "The facts about the app are not valid.");
        return id<never>(value.trim());
      };
      return connection.call(WS_METHODS.serverPrepareTriage, {
        client: { label: id("Skynet"), deviceType: "desktop", appVersion: fact(client?.version), os: fact(client?.os) },
      });
    },
  };
}
