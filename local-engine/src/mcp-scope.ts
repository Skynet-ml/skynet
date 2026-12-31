/**
 * Where the user switched an MCP server on or off: for one chat, and for one folder. T3 stores both, and a fork
 * and a side chat copy the switches of their source. The servers themselves come through Skynet's own tool server
 * of the chat (`mcp.ts`), so Skynet reads the switches when it builds that chat's tools.
 */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { inOrder } from "./in-order.ts";
import { OWN_PREFIX } from "./mcp.ts";
import { projectFor } from "./project.ts";
import { id, WS_METHODS } from "./t3.ts";
import { LocalChatError, type McpScopeApi, type McpSwitches } from "./types.ts";

/** The server names that T3 takes for a folder. */
const NAME = /^[a-z][a-z0-9_-]{0,47}$/;

function requireSwitches(switches: McpSwitches): McpSwitches {
  for (const [name, on] of Object.entries(switches)) {
    if (!NAME.test(name) || name.startsWith(OWN_PREFIX) || typeof on !== "boolean") {
      throw new LocalChatError("invalid", `${JSON.stringify(name)} is not the name of a user's server with true or false.`);
    }
  }
  return switches;
}

const withoutOwn = (switches: McpSwitches): McpSwitches =>
  Object.fromEntries(Object.entries(switches).filter(([name]) => !name.startsWith(OWN_PREFIX)));

export function createMcpScope(context: Context): McpScopeApi {
  const { connection, shell } = context;
  const ordered = inOrder();

  async function folderServers(projectId: string) {
    const { projectSettingsOverrides } = await connection.call(WS_METHODS.serverGetSettings, {});
    return projectSettingsOverrides[id<keyof typeof projectSettingsOverrides>(projectId)]?.mcpServers ?? {};
  }

  return {
    async get({ chatId, folder }) {
      await shell.ready();
      const projectId = folder === undefined ? undefined : shell.projectIdForFolder(folder.replace(/(?<=.)\/+$/, ""));
      const servers = projectId === undefined ? {} : await folderServers(projectId);
      return {
        chat: chatId === undefined ? {} : withoutOwn(shell.thread(chatId).toolOverrides?.mcpServers ?? {}),
        folder: withoutOwn(Object.fromEntries(Object.entries(servers).map(([name, { enabled }]) => [name, enabled]))),
      };
    },

    async setChat(chatId, switches) {
      const wanted = requireSwitches(switches);
      await shell.ready();
      const { mcpServers = {}, ...others } = shell.thread(chatId).toolOverrides ?? {};
      const own = Object.fromEntries(Object.entries(mcpServers).filter(([name]) => name.startsWith(OWN_PREFIX)));
      const next = { ...own, ...wanted };
      await connection.command({
        type: "thread.tool-overrides.set",
        commandId: newCommandId(),
        threadId: id(chatId),
        toolOverrides: { ...others, mcpServers: next },
      });
      const same = (now: McpSwitches) => Object.keys(now).length === Object.keys(next).length && Object.entries(next).every(([name, on]) => now[name] === on);
      await shell.until(() => (same(shell.thread(chatId).toolOverrides?.mcpServers ?? {}) ? true : undefined));
    },

    setFolder: (folder, switches) => ordered(async () => {
      const wanted = requireSwitches(switches);
      const projectId = id<never>(await projectFor(context, folder));
      const servers = await folderServers(projectId);
      // T3 changes one server of a folder at a time, so another server's own entry is never at risk.
      for (const [name, server] of Object.entries(servers)) {
        // An entry with a transport is a server that only this folder has, and not a switch.
        if (Object.hasOwn(wanted, name) || name.startsWith(OWN_PREFIX) || server.transport) continue;
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { removeProjectMcpServer: { projectId, name: id<never>(name) } } });
      }
      for (const [name, enabled] of Object.entries(wanted)) {
        if (servers[name as keyof typeof servers]?.enabled === enabled) continue;
        const server = { ...servers[name as keyof typeof servers], enabled };
        await connection.call(WS_METHODS.serverUpdateSettings, { patch: { setProjectMcpServer: { projectId, name: id<never>(name), server } } });
      }
    }),
  };
}
