/** Shell tabs in the chat folder. */
import type { Context } from "./context.ts";
import { openPty } from "./pty.ts";
import { projectScriptRuntimeEnv } from "./t3.ts";
import type { TerminalApi } from "./types.ts";

export function createTerminal({ connection, shell }: Context): TerminalApi {
  return {
    async open({ chatId, terminalId, columns, rows, stopOnSettle }, onOutput) {
      await shell.ready();
      const { worktreePath, projectId } = shell.thread(chatId);
      const folder = shell.folderPath(projectId);
      // The variables that T3's own terminals have, so a `t3.json` action finds its project.
      const env = projectScriptRuntimeEnv({ project: { cwd: folder }, worktreePath });
      return openPty(connection, { threadId: chatId, terminalId, cwd: worktreePath ?? folder, worktreePath, columns, rows, env, ...(stopOnSettle ? { stopOnSettle } : {}) }, onOutput);
    },
  };
}
