/** `openLocalChat` gives Skynet's UI and backend one object for all local CLI chats. */
import { withAccountPolicy } from "./account-policy.ts";
import { createApprovals } from "./approvals.ts";
import { createChanges } from "./changes.ts";
import { createChatSettings } from "./chat-settings.ts";
import { createCheckpoints } from "./checkpoints.ts";
import { T3Connection, type ConnectOptions } from "./connection.ts";
import type { Context } from "./context.ts";
import { createFiles } from "./files.ts";
import { createGit } from "./git.ts";
import { createImport } from "./import.ts";
import { createMcp, detachInheritedTools } from "./mcp.ts";
import { createMedia } from "./media.ts";
import { createModels } from "./models.ts";
import { PendingImports } from "./pending-imports.ts";
import { createProviders } from "./providers.ts";
import { createPullRequests } from "./pull-requests.ts";
import { withSavedPicks } from "./saved-picks.ts";
import { Shell } from "./shell.ts";
import { createSlashCommands } from "./slash-commands.ts";
import { createStorage } from "./storage.ts";
import { createStream } from "./stream.ts";
import { createSuggestions } from "./suggestions.ts";
import { createTerminal } from "./terminal.ts";
import { createThreads } from "./threads.ts";
import { createTurns } from "./turns.ts";
import type { LocalChat } from "./types.ts";
import { createUsage } from "./usage.ts";
import { createWorktrees } from "./worktrees.ts";

export type * from "./types.ts";
export type * from "./chat-stream.ts";
export { LocalChatError } from "./types.ts";
export { FATAL_EXIT_CODES, SidecarStartError, startSidecar, type Sidecar, type SidecarOptions } from "./sidecar.ts";

/** `stateFile` remembers imported chats whose permission mode T3 did not confirm yet. Set it whenever `import` is used. */
export async function openLocalChat(options: ConnectOptions & { readonly stateFile?: string }): Promise<LocalChat> {
  const connection = await T3Connection.connect(options);
  const shell = new Shell(connection);
  const context: Context = { connection, shell };
  const mcp = createMcp(context);
  const pending = options.stateFile ? new PendingImports(context, options.stateFile) : undefined;
  const stopDetaching = detachInheritedTools(context);
  const { threads, turns } = withSavedPicks(context, {
    threads: createThreads(context, mcp, pending),
    turns: withAccountPolicy(context, createTurns(context)),
  });
  return {
    threads,
    stream: createStream(context),
    // The import guard is the outer one: no send passes it before T3 confirms approval-required.
    turns: pending?.guard(turns) ?? turns,
    approvals: createApprovals(context),
    checkpoints: createCheckpoints(context),
    worktrees: createWorktrees(context),
    chatSettings: createChatSettings(context),
    slashCommands: createSlashCommands(context),
    models: createModels(context),
    providers: createProviders(context),
    usage: createUsage(context),
    suggestions: createSuggestions(context),
    terminal: createTerminal(context),
    mcp,
    import: createImport(context, pending),
    storage: createStorage(context),
    changes: createChanges(context),
    git: createGit(context),
    pullRequests: createPullRequests(context),
    files: createFiles(context),
    media: createMedia(context),
    get connectionState() {
      return connection.state;
    },
    onConnectionState: (listener) => connection.onState(listener),
    async close() {
      pending?.close();
      stopDetaching();
      shell.close();
      await connection.close();
    },
  };
}
