/** Skynet's rule for a usage limit: before a turn, the chat moves to another account of the same CLI that has room. */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { exhaustedUsageWindow, id, WS_METHODS, type ServerProvider } from "./t3.ts";
import type { TurnsApi } from "./types.ts";

/**
 * The account to move to, or `null` to stay: there is room, or no other account can take the chat.
 * The first one in `order` wins; the accounts that it does not name come last, in T3's order.
 */
export function pickAccount(
  providers: ReadonlyArray<ServerProvider>,
  account: string,
  model: string,
  now: number,
  order: ReadonlyArray<string> = [],
): string | null {
  const current = providers.find((provider) => provider.instanceId === account);
  if (!current || !exhaustedUsageWindow(current, now, model)) return null;
  const place = (provider: ServerProvider) => (order.includes(provider.instanceId) ? order.indexOf(provider.instanceId) : order.length);
  const other = providers.toSorted((a, b) => place(a) - place(b)).find(
    (provider) =>
      provider.instanceId !== account &&
      provider.driver === current.driver &&
      provider.enabled &&
      provider.installed &&
      provider.availability !== "unavailable" &&
      provider.auth.status !== "unauthenticated" &&
      provider.models.some((entry) => entry.slug === model) &&
      !exhaustedUsageWindow(provider, now, model),
  );
  return other?.instanceId ?? null;
}

async function leaveLimitedAccount({ connection, shell, accountOrder }: Context, chatId: string): Promise<void> {
  await shell.ready();
  const { activeRunId, modelSelection } = shell.thread(chatId);
  // T3 refuses a move during a run, and a message to a running chat starts no turn.
  if (activeRunId !== null) return;
  const { providers } = await connection.call(WS_METHODS.serverGetConfig, {});
  const account = pickAccount(providers, modelSelection.instanceId, modelSelection.model, Date.now(), accountOrder);
  if (account === null) return;
  await connection.command({
    type: "provider.switch",
    commandId: newCommandId(),
    threadId: id(chatId),
    modelSelection: { ...modelSelection, instanceId: id(account) },
  });
}

export function withAccountPolicy(context: Context, turns: TurnsApi): TurnsApi {
  return {
    ...turns,
    async send(chatId, { switchAccountAtLimit = true, ...input }) {
      if (switchAccountAtLimit) await leaveLimitedAccount(context, chatId);
      return turns.send(chatId, input);
    },
  };
}
