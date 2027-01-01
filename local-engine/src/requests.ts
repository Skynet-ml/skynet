/** The user's answers to what an agent asks for in the chat: a secret, a link to a computer, a move of the chat, a report. */
import { readAgentRequest, type AgentRequest } from "./agent-request.ts";
import type { Context } from "./context.ts";
import type { HeldRequests } from "./handoff.ts";
import { id, WS_METHODS } from "./t3.ts";
import { LocalChatError, type RequestsApi } from "./types.ts";

export function createRequests(context: Context, moves: HeldRequests): RequestsApi {
  const { connection } = context;

  /** T3 takes an answer once. It can also end the request with a failure, so the caller gets the state after it. */
  async function answered(chatId: string, requestId: string, answer: () => Promise<unknown>): Promise<AgentRequest> {
    // T3 itself still takes an answer to a request of a removed turn.
    if ((await readAgentRequest(context, chatId, requestId)).status !== "pending") {
      throw new LocalChatError("refused", "This request has an answer.", { reason: "already_answered" });
    }
    await withoutValue(answer);
    return readAgentRequest(context, chatId, requestId);
  }

  const answerSecret = (
    chatId: string,
    requestId: string,
    answer: { readonly type: "save"; readonly secret: string } | { readonly type: "save"; readonly values: Readonly<Record<string, string>> } | { readonly type: "reference"; readonly reference: never } | { readonly type: "decline" },
  ) => answered(chatId, requestId, () => connection.call(WS_METHODS.secretsAnswerRequest, { threadId: id<never>(chatId), turnItemId: id<never>(requestId), answer }));

  const answerLink = (chatId: string, requestId: string, answer: { readonly type: "use-existing"; readonly environmentId: never } | { readonly type: "decline" }) =>
    answered(chatId, requestId, () => connection.call(WS_METHODS.peerLinksAnswerRequest, { threadId: id<never>(chatId), turnItemId: id<never>(requestId), answer }));

  return {
    async read(chatId, requestId) {
      const request = await readAgentRequest(context, chatId, requestId);
      // T3 gets the yes only when the chat is free. A request that ended in the meantime stays ended.
      return request.status === "pending" && moves.holds(chatId, requestId) ? { ...request, status: "accepted", answerable: false } : request;
    },

    saveSecret(chatId, requestId, values) {
      const single = values[""];
      return answerSecret(chatId, requestId, single === undefined ? { type: "save", values } : { type: "save", secret: single });
    },

    declineSecret: (chatId, requestId) => answerSecret(chatId, requestId, { type: "decline" }),

    async storeSecret(chatId, value) {
      const { file } = await withoutValue(() => connection.call(WS_METHODS.secretsStorePasted, { threadId: id<never>(chatId), value }));
      return { file };
    },

    saveReference: (chatId, requestId, reference) => answerSecret(chatId, requestId, { type: "reference", reference: reference as never }),

    async storeReference(chatId, reference) {
      const { file } = await withoutValue(() => connection.call(WS_METHODS.secretsStorePasted, { threadId: id<never>(chatId), reference: reference as never }));
      return { file };
    },

    async useLinked(chatId, requestId, environmentId) {
      // T3 ends the request with a failure for a computer that is not linked. A list that is old must not cost the user the request.
      const { links } = await connection.call(WS_METHODS.peerLinksList, {});
      if (!links.some((link) => link.environmentId === environmentId && link.status !== "expired")) {
        throw new LocalChatError("not_found", "This computer is not linked.", { reason: "not_linked" });
      }
      return answerLink(chatId, requestId, { type: "use-existing", environmentId: id<never>(environmentId) });
    },

    declineLink: (chatId, requestId) => answerLink(chatId, requestId, { type: "decline" }),

    declineHandoff(chatId, requestId) {
      moves.drop(chatId, requestId);
      return answered(chatId, requestId, () => connection.call(WS_METHODS.threadHandoffCancel, { threadId: id<never>(chatId), turnItemId: id<never>(requestId) }));
    },

    closeReport: (chatId, requestId, answer) =>
      answered(chatId, requestId, () =>
        connection.call(WS_METHODS.agentFeedbackAnswerRequest, { threadId: id<never>(chatId), turnItemId: id<never>(requestId), answer })),

    async sendToMaker(chatId, reason) {
      try {
        const { feedbackId } = await connection.call(WS_METHODS.providerUploadFeedback, { threadId: id<never>(chatId), ...(reason ? { reason } : {}) });
        return { id: feedbackId };
      } catch (error) {
        // T3 gives one error for every case, and only its raw English cause tells them apart.
        const { cause } = ((error as Error).cause ?? {}) as { readonly cause?: unknown };
        const text = typeof cause === "string" ? cause : "";
        const reason = /^No provider session/.test(text) ? "no_session" : /no longer running/.test(text) ? "session_ended" : /does not support/.test(text) ? "not_supported" : undefined;
        if (!(error instanceof LocalChatError) || !reason) throw error;
        throw new LocalChatError(reason === "not_supported" ? "unsupported" : "refused", error.message, { reason });
      }
    },
  };
}

/**
 * A request that does not fit T3's schema fails with the value in its text, and the headless API writes some errors to
 * the log. So the first error stays here, and the caller gets only its code and its reason.
 */
async function withoutValue<T>(call: () => Promise<T>): Promise<T> {
  try {
    return await call();
  } catch (error) {
    if (!(error instanceof LocalChatError)) throw new LocalChatError("invalid", "The answer does not fit.");
    const { reason } = (error.cause ?? {}) as { readonly reason?: unknown };
    throw new LocalChatError(error.code, "T3 did not take the answer.", {
      ...(error.t3Tag ? { t3Tag: error.t3Tag } : {}),
      ...(typeof reason === "string" ? { reason } : {}),
    });
  }
}
