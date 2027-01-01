/** The approval and question cards, and the results, of Skynet's own tools in a chat on the local chat engine. */
import { pairedMay } from "@/shared/lib/paired-may";
import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import { readServerSentEvents } from "@/shared/lib/sse";
import type { GeneralistAgentHandlers } from "./stream";
import { dispatchGeneralistEvent } from "./stream-events";

const FIRST_WAIT_MS = 500;
const LONGEST_WAIT_MS = 15_000;

/** The turn itself shows the calls. A `tool_end` is read here only for what the panel does with its result. */
const CARD_EVENTS = new Set([
  "pending_approval",
  "approval_resolved",
  "approval_expired",
  "user_input_request",
  "user_input_resolved",
]);

export type ToolCardHandlers = Required<
  Pick<
    GeneralistAgentHandlers,
    "onPendingApproval" | "onApprovalResolved" | "onApprovalExpired" | "onUserInputRequest" | "onUserInputResolved"
  >
> & {
  /** The stream opened: each card that `isToolCard` knows and that is not in `ids` closed while nobody read. */
  onOpenCards: (ids: ReadonlySet<string>) => void;
  /**
   * A call ended at `at`, in milliseconds. This page gets each call one time, also after a lost stream, and no call
   * from before the page loaded. Only Skynet's own server writes here, so another MCP server cannot fake a name.
   */
  onToolEnd: (ev: Parameters<NonNullable<GeneralistAgentHandlers["onToolEnd"]>>[0], at: number) => void;
};

// The server's times are in microseconds.
const PAGE_LOADED = Date.now() * 1000;
/** The time of the last ended call that this page got, for each chat. */
const lastEnds = new Map<string, number>();

/** The chat of each open card. */
const cards = new Map<string, string>();

/**
 * Whether a card belongs to one of Skynet's own tools. Its own stream says when it closes, so the start or the end of
 * a turn does not remove it.
 */
export const isToolCard = (id: string): boolean => cards.has(id);

const toolChat = (chatId: string, path: string) =>
  apiUrl(`/local/engine/chats/${encodeURIComponent(chatId)}/${path}`, "local");

/** Follows the cards of one chat until the result is called. A lost stream opens again by itself. */
export function followToolCards(chatId: string, handlers: ToolCardHandlers): () => void {
  const controller = new AbortController();
  const { signal } = controller;
  void (async () => {
    let wait = FIRST_WAIT_MS;
    while (!signal.aborted) {
      try {
        const response = await fetchWithAuthRetry(
          toolChat(chatId, `tool-events?after=${lastEnds.get(chatId) ?? PAGE_LOADED}`),
          { signal },
        );
        // A 404 can also mean that the engine still starts, so each failed answer gets a later try.
        if (response.ok && response.body) {
          await readServerSentEvents(response.body, ({ event, data }) => {
            if (signal.aborted) return;
            wait = FIRST_WAIT_MS;
            if (event === "open_cards") {
              const open = new Set((data.ids as unknown[]).map(String));
              handlers.onOpenCards(open);
              for (const [id, chat] of cards) if (chat === chatId && !open.has(id)) cards.delete(id);
            }
            if (event === "tool_end" && Number(data.at) > (lastEnds.get(chatId) ?? PAGE_LOADED)) {
              const at = Number(data.at);
              lastEnds.set(chatId, at);
              const end = { onToolEnd: (ev) => handlers.onToolEnd(ev, at / 1000) } as GeneralistAgentHandlers;
              dispatchGeneralistEvent(end, event, data, () => "");
            }
            if (!CARD_EVENTS.has(event)) return;
            const id = String(data.id ?? data.request_id);
            if (event === "pending_approval" || event === "user_input_request") cards.set(id, chatId);
            // The handlers never throw for these events, and only a turn's `error` event needs the last text.
            dispatchGeneralistEvent(handlers as unknown as GeneralistAgentHandlers, event, data, () => "");
            if (event !== "pending_approval" && event !== "user_input_request") cards.delete(id);
          });
        }
      } catch {
        // The loop opens it again.
      }
      if (signal.aborted) return;
      await new Promise((resolve) => setTimeout(resolve, wait));
      wait = Math.min(wait * 2, LONGEST_WAIT_MS);
    }
  })();
  return () => controller.abort();
}

/** Whether Skynet's own gate decides about a call that the CLI asks about, so that the user must not see two cards. */
export async function skynetDecides(chatId: string, tool: string, args: unknown): Promise<boolean> {
  // The server checks the whole name. This only saves a request for the tools of others.
  if (!/^(mcp__)?skynet-/.test(tool)) return false;
  // A link that only reads does not decide about a call.
  if (!pairedMay("POST /local/engine/turns")) return false;
  const response = await fetchWithAuthRetry(toolChat(chatId, "tool-gate"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tool, arguments: args ?? {} }),
  });
  return response.ok && ((await response.json()) as { decides?: unknown }).decides === true;
}
