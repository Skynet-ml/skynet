import { getConversation } from "@/features/agent-panel";
import { msg } from "@/shared/lib/messages";
import type { HelpAttachment, HelpKind } from "../types";

/** The Mac app's part. It removes secrets, tokens, emails and home paths before it gives a text. */
interface HelpBridge {
  helpDetails?: () => Promise<{ version: string; system: string; log: string } | null>;
  cleanForHelp?: (text: string) => Promise<string | null>;
}

/** The hosted route refuses a longer item. */
const MAX_CONTENT = 60_000;
/** A slow chat read must not hold the dialog closed. */
const CHAT_READ_MS = 4_000;
/** The Mac app cleans at most 200,000 characters. */
const MAX_CLEAN = 180_000;

/** The newest part of a long text, because a problem shows at the end. */
const clip = (text: string) => text.slice(-MAX_CONTENT).trim();

/** The open chat as clean text, or "" when it cannot be read or cleaned. */
async function chatText(bridge: HelpBridge, chatId: string): Promise<string> {
  if (!bridge.cleanForHelp) return "";
  const chat = await getConversation(chatId, AbortSignal.timeout(CHAT_READ_MS));
  const text = (chat?.messages ?? [])
    .filter((message) => !message.hidden && message.content.trim())
    .map((message) => `[${message.role}]\n${message.content.trim()}`)
    .join("\n\n");
  // Clean first and clip after: a clip can cut a secret so that its rest is not found.
  return text ? ((await bridge.cleanForHelp(text.slice(-MAX_CLEAN))) ?? "") : "";
}

/**
 * Collect what can go with the user's words. A part that cannot be read is left out.
 * The conversation starts cleared: only the user adds it. The log too in feedback, because its
 * lines can name the user's projects and servers.
 */
export async function readHelpAttachments(chatId: string | null, kind: HelpKind): Promise<HelpAttachment[]> {
  const bridge = (window as unknown as { skynetDesktop?: HelpBridge }).skynetDesktop ?? {};
  const [details, chat] = await Promise.all([
    Promise.resolve(bridge.helpDetails?.()).catch(() => null),
    chatId ? chatText(bridge, chatId).catch(() => "") : "",
  ]);
  const found: HelpAttachment[] = [
    {
      id: "system",
      label: msg("ask_for_help.item_system"),
      content: details ? `Skynet ${details.version}\n${details.system}` : "",
      included: true,
    },
    { id: "log", label: msg("ask_for_help.item_log"), content: clip(details?.log ?? ""), included: kind === "agent" },
    { id: "chat", label: msg("ask_for_help.item_chat"), content: clip(chat), included: false },
  ];
  return found.filter((item) => item.content);
}

/** The user's words with the chosen items under them, as one message. */
export function helpPrompt(message: string, items: HelpAttachment[]): string {
  return [
    msg("ask_for_help.agent_prompt"),
    message,
    ...items.map((item) => `--- ${item.label} ---\n${item.content}`),
  ].join("\n\n");
}
