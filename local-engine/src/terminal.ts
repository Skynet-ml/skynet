/** Shell tabs in the chat folder. */
import type { Context } from "./context.ts";
import { openPty } from "./pty.ts";
import type { TerminalApi } from "./types.ts";

export function createTerminal({ connection, shell }: Context): TerminalApi {
  return {
    async open({ chatId, terminalId, columns, rows }, onOutput) {
      await shell.ready();
      const { worktreePath, projectId } = shell.thread(chatId);
      const cwd = worktreePath ?? shell.folderPath(projectId);
      return openPty(connection, { threadId: chatId, terminalId, cwd, worktreePath, columns, rows }, onOutput);
    },
  };
}
