/**
 * Skynet's own tools for one chat: a disabled MCP server in T3's settings, switched on for that chat only. The user's
 * servers come through it too. The servers in a CLI's own config are only reported and signed in here.
 */
import { createHash } from "node:crypto";
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { WS_METHODS, id } from "./t3.ts";
import { LocalChatError, type ChatToolServer, type McpApi, type McpSignInTarget, type Unsubscribe } from "./types.ts";

/** T3 allows `[a-z][a-z0-9_-]*`, 48 characters at most, so the chat id is hashed. */
export const serverName = (chatId: string) => `${OWN_PREFIX}${createHash("sha256").update(chatId).digest("hex").slice(0, 16)}`;

export const OWN_PREFIX = "skynet-";
/**
 * T3 has no call that only asks. "Complete" first looks whether the browser already finished, and then refuses this
 * address before it gives anything to the CLI.
 */
const NO_CALLBACK = "http://";

const wire = ({ chatId, providerThreadId, server }: McpSignInTarget) => ({
  threadId: id<never>(chatId), providerThreadId: id<never>(providerThreadId), server,
});

export function createMcp({ connection }: Context): McpApi {
  const write = (name: string, server: ChatToolServer | null) =>
    connection.call(WS_METHODS.serverUpdateSettings, {
      patch: {
        mcpServers: {
          [name]: server && {
            enabled: false,
            transport: {
              type: "http",
              url: server.url,
              headers: [{ name: id("Authorization"), value: `Bearer ${server.token}`, sensitive: true }],
            },
          },
        },
      },
    });
  return {
    serverName,
    async register(chatId, server) {
      const name = serverName(chatId);
      await write(name, server);
      return name;
    },
    async unregister(chatId) {
      await write(serverName(chatId), null);
    },
    async failures() {
      const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
      return providers.flatMap((provider) =>
        (provider.mcpStartupFailures ?? [])
          .filter(({ name }) => !name.startsWith(OWN_PREFIX))
          .map(({ name, signIn }) => ({
            account: provider.instanceId,
            driver: provider.driver,
            server: name,
            signIn: signIn ? { chatId: signIn.threadId, providerThreadId: signIn.providerThreadId, server: name } : null,
          })),
      );
    },
    async signIn(target) {
      const { authorizationUrl } = await connection.call(WS_METHODS.providerMcpSignInStart, wire(target));
      return { url: authorizationUrl };
    },
    async signInFinished(target) {
      try {
        await connection.call(WS_METHODS.providerMcpSignInComplete, { ...wire(target), callbackUrl: NO_CALLBACK });
        return true;
      } catch (error) {
        if (error instanceof LocalChatError && error.t3Tag === "ProviderMcpSignInError") return false;
        throw error;
      }
    },
  };
}

/**
 * A chat that an agent starts with T3's own tools gets a copy of its parent's switches, so also the parent's Skynet
 * tools. T3 refuses a change while the chat works, so this takes effect after its first turn, not before it.
 */
export function detachInheritedTools({ connection, shell }: Context): Unsubscribe {
  const busy = new Set<string>();
  return shell.onChange(() => {
    for (const thread of shell.threads()) {
      const servers = Object.entries(thread.toolOverrides?.mcpServers ?? {});
      const own = servers.filter(([name]) => !name.startsWith(OWN_PREFIX) || name === serverName(thread.id));
      if (thread.createdBy !== "agent" || thread.activeRunId !== null || own.length === servers.length || busy.has(thread.id)) continue;
      busy.add(thread.id);
      connection
        .command({
          type: "thread.tool-overrides.set",
          commandId: newCommandId(),
          threadId: thread.id,
          toolOverrides: { ...thread.toolOverrides, mcpServers: Object.fromEntries(own) },
        })
        .catch((error: LocalChatError) => {
          // Work that still waits in the chat. The next change of the chat list tries again.
          if (error.code !== "refused" && error.code !== "disconnected") console.warn(`T3 kept the inherited tools of a chat: ${error.message}`);
        })
        .finally(() => busy.delete(thread.id));
    }
  }, () => {});
}
