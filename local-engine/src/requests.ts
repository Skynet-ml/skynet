/** The user's answers to what an agent asks for in the chat: a secret, a link to a computer, a move of the chat. */
import { readAgentRequest, type AgentRequest } from "./agent-request.ts";
import type { Context } from "./context.ts";
import { id, WS_METHODS } from "./t3.ts";
import { LocalChatError, type RequestsApi } from "./types.ts";

export function createRequests(context: Context): RequestsApi {
  const { connection } = context;

  /** T3 takes an answer once. It can also end the request with a failure, so the caller gets the state after it. */
  async function answered(chatId: string, requestId: string, answer: () => Promise<unknown>): Promise<AgentRequest> {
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
    read: (chatId, requestId) => readAgentRequest(context, chatId, requestId),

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

    declineHandoff: (chatId, requestId) =>
      answered(chatId, requestId, () => connection.call(WS_METHODS.threadHandoffCancel, { threadId: id<never>(chatId), turnItemId: id<never>(requestId) })),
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
