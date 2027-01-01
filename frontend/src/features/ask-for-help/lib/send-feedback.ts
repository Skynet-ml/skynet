import { engineCall, EngineError } from "@/features/local-engine";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { apiPath } from "@/shared/lib/api-route";
import { msg } from "@/shared/lib/messages";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";
import type { HelpAttachment, SendState } from "../types";

const SEND_MS = 30_000;

/** The user's next step for a refused or lost send. The server's own error text never shows. */
function failure(status: number, code: string): string {
  if (status === 401 || status === 409) return msg("ask_for_help.failed_sign_in");
  if (code.startsWith("hosted_link.")) return msg("ask_for_help.failed_unreachable");
  // A server without the route, or without a team inbox.
  if ([403, 404, 405, 503].includes(status)) return msg("ask_for_help.failed_unavailable");
  if (status === 425) return msg("ask_for_help.failed_pending");
  if (status === 429) return msg("ask_for_help.failed_too_many");
  if (status === 413 || status === 422) return msg("ask_for_help.failed_too_long");
  return msg("ask_for_help.failed_server");
}

/**
 * Send feedback to the Skynet team through the linked account. Null when `signal` stopped it.
 * The server sends one email for each `id`, so a send whose answer got lost can run again.
 */
export async function sendFeedback(
  message: string,
  items: HelpAttachment[],
  signal: AbortSignal,
  id?: string,
): Promise<SendState | null> {
  try {
    // Always the hosted path: the Mac's own server has no team inbox, and an
    // app with no linked account must get the proxy's refusal.
    const res = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}${apiPath("/feedback", "hosted")}`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(id ? { "Idempotency-Key": encodeURIComponent(id) } : {}),
      },
      body: JSON.stringify({
        message,
        attachments: items.map(({ label, content }) => ({ label, content })),
      }),
      signal: AbortSignal.any([signal, AbortSignal.timeout(SEND_MS)]),
    });
    const body = (await res.json().catch(() => null)) as { reference?: unknown; code?: unknown } | null;
    if (res.ok && typeof body?.reference === "string") return { status: "sent", reference: body.reference };
    return { status: "failed", reason: failure(res.status, typeof body?.code === "string" ? body.code : "") };
  } catch {
    return signal.aborted ? null : { status: "failed", reason: msg("ask_for_help.failed_unreachable") };
  }
}

/** Ask Codex to send a report with the logs of the chat to OpenAI. */
export async function sendToMaker(chatId: string, reason: string): Promise<SendState> {
  try {
    const { id } = await engineCall<{ id: string }>("requests", "sendToMaker", chatId, reason);
    return { status: "sent", reference: id };
  } catch (error) {
    const why = error instanceof EngineError ? error.reason : undefined;
    return {
      status: "failed",
      reason: msg(
        why === "no_session" || why === "session_ended" ? "ask_for_help.maker_no_session" : "ask_for_help.maker_failed",
      ),
    };
  }
}
