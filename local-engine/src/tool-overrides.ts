import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { inOrder } from "./in-order.ts";
import { id } from "./t3.ts";

type Switches = Readonly<Record<string, boolean>>;

/**
 * Changes the MCP switches of a chat. T3 replaces all tool settings of a chat at once, and the chat list shows them
 * a moment later. So each change waits for the one before it, and for the list.
 */
export function changeMcpSwitches(context: Context, chatId: string, change: (now: Switches) => Switches): Promise<void> {
  const { connection, shell } = context;
  context.switchOrder ??= inOrder();
  return context.switchOrder(async () => {
    const { mcpServers = {}, ...others } = shell.thread(chatId).toolOverrides ?? {};
    const next = change(mcpServers);
    await connection.command({
      type: "thread.tool-overrides.set",
      commandId: newCommandId(),
      threadId: id(chatId),
      toolOverrides: { ...others, mcpServers: next },
    });
    const same = (now: Switches) => Object.keys(now).length === Object.keys(next).length && Object.entries(next).every(([name, on]) => now[name] === on);
    await shell.until(() => {
      const chat = [...shell.threads()].find((thread) => thread.id === chatId);
      // A chat that a person deletes in this moment has nothing more to show.
      return !chat || same(chat.toolOverrides?.mcpServers ?? {}) ? true : undefined;
    });
  });
}
