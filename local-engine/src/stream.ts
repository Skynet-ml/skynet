/** Opens one chat: a snapshot of the newest turns first, then frames. */
import type { Context } from "./context.ts";
import { FrameBuilder } from "./frames.ts";
import { addEarlierPage, readDetails, toChatView, toMessages, type LoadedState } from "./snapshot.ts";
import { ORCHESTRATION, applyThreadStreamItem, id, initialThreadStreamState, type T3Projection, type ThreadStreamState } from "./t3.ts";
import type { ChatUpdate, LocalChatError, StreamApi, Unsubscribe } from "./types.ts";

export function createStream(context: Context): StreamApi {
  const { connection, shell } = context;
  return {
    open(chatId, onUpdate: (update: ChatUpdate) => void) {
      let state: ThreadStreamState = initialThreadStreamState;
      let eventLogId: string | undefined;
      let frames = new FrameBuilder();
      let chatView = "";
      let closed = false;
      const outputs = new Map<string, Unsubscribe>();

      const send = (update: ChatUpdate) => {
        if (!closed) onUpdate(update);
      };
      const loaded = () => (state.projection ? (state as LoadedState) : undefined);
      const isListed = () => shell.summaries().some((chat) => chat.id === chatId);

      let last: Promise<unknown> = Promise.resolve();
      /** Live items and older pages change the same state, so each waits for the one before. */
      const inOrder = (work: () => Promise<void>): Promise<void> => {
        const result = last.then(work);
        last = result.catch(() => {});
        return result;
      };

      const sendSnapshot = async (current: LoadedState) => {
        for (const stop of outputs.values()) stop();
        outputs.clear();
        // The chat list is another stream, so a new chat can be missing there for a moment.
        await shell.until(() => (isListed() || closed ? true : undefined));
        if (closed) return;
        const next = new FrameBuilder();
        const messages = toMessages(current.projection, next, await readDetails(connection, current.projection, next));
        const view = toChatView(context, current);
        frames = next;
        chatView = JSON.stringify(view);
        send({ type: "snapshot", snapshot: { ...view, messages } });
        followOutputs();
      };

      const sendChat = () => {
        const current = loaded();
        // A deleted chat has no view. `threads.watch` tells the UI.
        if (!current || chatView === "" || !isListed()) return;
        const snapshot = toChatView(context, current);
        const key = JSON.stringify(snapshot);
        if (key === chatView) return;
        chatView = key;
        send({ type: "chat", snapshot });
      };

      const followOutputs = () => {
        const running = new Set(frames.runningCommands());
        for (const [itemId, stop] of outputs) {
          if (running.has(itemId)) continue;
          stop();
          outputs.delete(itemId);
        }
        for (const itemId of running) {
          if (outputs.has(itemId) || closed) continue;
          const stop = connection.subscribe(
            ORCHESTRATION.subscribeCommandOutput,
            () => ({ threadId: id<never>(chatId), itemId: id<never>(itemId) }),
            (output) => {
              const next = frames.output(itemId, output);
              if (next) send({ type: "frame", turnId: next.turnId, sequence: state.sequence, frame: next.frame });
              if (!output.running) stop();
            },
            // The end of the call still brings the whole output.
            () => {},
          );
          outputs.set(itemId, stop);
        }
      };

      const stops = [connection.onState((connectionState) => send({ type: "connection", state: connectionState })), shell.onChange(sendChat, () => {})];
      const onError = (error: LocalChatError) => send({ type: "error", error });
      void shell.ready().then(() => {
        if (closed) return;
        stops.push(
          connection.subscribe(
            ORCHESTRATION.subscribeThread,
            () => ({
              threadId: id<T3Projection["thread"]["id"]>(chatId),
              acceptTextDeltas: true,
              acceptBoundedSnapshot: true,
              ...(state.projection && eventLogId !== undefined ? { afterSequence: state.sequence, eventLogId: id<never>(eventLogId) } : {}),
            }),
            (item) =>
              inOrder(async () => {
                if ("eventLogId" in item && item.eventLogId !== undefined) eventLogId = item.eventLogId;
                state = applyThreadStreamItem(state, item);
                const current = loaded();
                if (!current) return;
                if (item.kind === "snapshot" || chatView === "") return sendSnapshot(current);
                for (const { turnId, frame } of frames.next(current.projection, await readDetails(connection, current.projection, frames))) {
                  send({ type: "frame", turnId, sequence: state.sequence, frame });
                }
                followOutputs();
                if (item.kind === "event") sendChat();
              }),
            onError,
            // T3 gives this one tag to a missing chat, a busy database and a lost replay. Only the first is final.
            (error) => error.t3Tag === "OrchestrationV2GetThreadProjectionError" && isListed(),
          ),
        );
      }, onError);

      const stop = () => {
        closed = true;
        for (const end of [...stops, ...outputs.values()]) end();
      };
      let earlier: Promise<void> | undefined;
      const loadEarlier = () =>
        (earlier ??= inOrder(async () => {
          const current = loaded();
          if (!current || current.historyCursor === null) return;
          const next = await addEarlierPage(connection, current);
          state = next;
          await sendSnapshot(next);
        }).finally(() => (earlier = undefined)));
      return Object.assign(stop, { loadEarlier });
    },
  };
}
