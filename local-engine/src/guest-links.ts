/**
 * T3's guest links: a person without an account follows one live chat through T3 Connect and proposes messages.
 * The user sends or dismisses each message. The guest sees Skynet's page (`guest/`), which T3's server sends.
 */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import { ORCHESTRATION, WS_METHODS, applyThreadStreamItem, id, initialThreadStreamState, type T3Projection, type ThreadStreamState } from "./t3.ts";
import { LocalChatError, type GuestLink, type GuestLinksApi } from "./types.ts";

type T3GuestShare = NonNullable<T3Projection["thread"]["guestShare"]>;

const toLink = (share: T3GuestShare): GuestLink => ({
  id: share.id,
  guestName: share.guestName,
  expiresAt: share.expiresAt,
  waiting: share.messages
    .filter(({ status }) => status === "pending")
    .map(({ id, text, submittedAt, attachments = [] }) => ({
      id,
      text,
      submittedAt,
      files: attachments.map((file) => ({ id: file.id, name: file.name, mimeType: file.mimeType })),
    })),
});

/** `beforeSend` refuses for a chat that must not start a turn yet. */
export function createGuestLinks({ connection, shell }: Context, beforeSend: (chatId: string) => Promise<unknown>): GuestLinksApi {
  return {
    async overview() {
      const [settings, { shares }] = await Promise.all([connection.call(WS_METHODS.serverGetSettings, {}), connection.call(WS_METHODS.guestShareList, {})]);
      return {
        enabled: settings.guestSharingEnabled,
        links: shares.map(({ threadId, shareId, title, guestName, expiresAt }) => ({ chatId: threadId, id: shareId, title, guestName, expiresAt: expiresAt ?? null })),
      };
    },

    async setEnabled(enabled) {
      await connection.call(WS_METHODS.serverUpdateSettings, { patch: { guestSharingEnabled: enabled } });
    },

    watch(chatId, onChange, onError) {
      let ended = false;
      let enabled: boolean | undefined;
      let last = "";
      let stopConfig = () => {};
      let stopChat: (() => void) | undefined;
      const emit = (link: GuestLink | null) => {
        const state = { enabled: enabled === true, link };
        const text = JSON.stringify(state);
        if (ended || text === last) return;
        last = text;
        onChange(state);
      };
      const stop = () => {
        ended = true;
        stopConfig();
        stopChat?.();
      };
      const fail = (error: LocalChatError) => {
        if (ended) return;
        stop();
        onError(error);
      };
      const setEnabled = (on: boolean) => {
        if (ended || on === enabled) return;
        enabled = on;
        stopChat?.();
        stopChat = undefined;
        // Off is the default, and T3 ends every link then. So a chat costs no second stream.
        if (!on) return emit(null);
        let state: ThreadStreamState = initialThreadStreamState;
        stopChat = connection.subscribe(
          ORCHESTRATION.subscribeThread,
          () => ({ threadId: id<T3Projection["thread"]["id"]>(chatId), acceptBoundedSnapshot: true }),
          (item) => {
            state = applyThreadStreamItem(state, item);
            if (!state.projection) return;
            const share = state.projection.thread.guestShare;
            emit(share ? toLink(share) : null);
          },
          fail,
        );
      };
      stopConfig = connection.subscribe(
        WS_METHODS.subscribeServerConfig,
        () => ({}),
        (event) => {
          if (event.type === "snapshot") setEnabled(event.config.settings.guestSharingEnabled);
          else if (event.type === "settingsUpdated") setEnabled(event.payload.settings.guestSharingEnabled);
        },
        fail,
      );
      return stop;
    },

    async create(chatId) {
      await shell.ready();
      shell.thread(chatId);
      try {
        const { url } = await connection.call(WS_METHODS.guestShareCreate, { threadId: id<never>(chatId) });
        return { url };
      } catch (error) {
        if (!(error instanceof LocalChatError) || error.t3Tag !== "GuestShareCreateError") throw error;
        const { reason } = error.cause as { readonly reason: string };
        throw new LocalChatError("refused", error.message, { cause: error.cause, t3Tag: error.t3Tag, reason });
      }
    },

    async close(chatId, linkId) {
      await connection.command({ type: "thread.guest-share.close", commandId: newCommandId(), threadId: id(chatId), shareId: id(linkId) });
    },

    async dismiss(chatId, messageId) {
      await connection.command({ type: "thread.guest-message.dismiss", commandId: newCommandId(), threadId: id(chatId), guestMessageId: id(messageId) });
    },

    async send(chatId, messageId) {
      await beforeSend(chatId);
      // T3 takes the text and the files from the stored message. The same id twice is stored once.
      const commandId = id<ReturnType<typeof newCommandId>>(`skynet:guest:${messageId}`);
      await connection.command({
        type: "message.dispatch",
        commandId,
        threadId: id(chatId),
        messageId: id(commandId),
        guestMessageId: id(messageId),
        text: "",
        attachments: [],
        dispatchMode: { type: "queue_after_active" },
        createdBy: "user",
        creationSource: "web",
      });
    },
  };
}
