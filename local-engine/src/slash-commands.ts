/** The slash commands of a CLI account, for the composer's menu. */
import type { Context } from "./context.ts";
import { id, WS_METHODS } from "./t3.ts";
import { LocalChatError, type SlashCommandsApi } from "./types.ts";

/**
 * T3 does not send these to a CLI. `/clear` would empty a session that T3 still uses, and `/fork` makes a chat
 * that T3 does not know. Skynet has its own commands for both.
 */
const NOT_SENT: ReadonlySet<string> = new Set(["clear", "fork"]);

export function createSlashCommands({ connection }: Context): SlashCommandsApi {
  return {
    async list(account, folder) {
      const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
      const provider = providers.find((entry) => entry.instanceId === account);
      if (!provider) throw new LocalChatError("not_found", `There is no account ${account}.`);
      // T3 scans the folder only when its last scan is old or not complete.
      const scan = folder
        ? (await connection.call(WS_METHODS.serverRefreshProviders, { instanceId: id(account), cwd: folder, workspaceSnapshotsOnDemand: true }))
            .providers.find((entry) => entry.instanceId === account)
            ?.workspaceSnapshots?.find((snapshot) => snapshot.cwd === folder)
        : undefined;
      const names = new Set<string>();
      const commands = (scan?.slashCommands ?? provider.slashCommands).filter(({ name }) => {
        if (NOT_SENT.has(name) || names.has(name)) return false;
        names.add(name);
        return true;
      });
      return {
        commands: commands.map(({ name, description, input }) => ({ name, description: description ?? "", hint: input?.hint ?? "" })),
        more: scan?.slashCommandsPending === true,
      };
    },
  };
}
