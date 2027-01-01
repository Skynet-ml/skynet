import { getConversation } from "@/features/agent-panel";
import { engineCall, EngineError } from "@/features/local-engine";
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

/** The engine refuses a longer fact about the app. */
const MAX_FACT = 100;

/** The newest part of a long text, because a problem shows at the end. */
const clip = (text: string) => text.slice(-MAX_CONTENT).trim();

const helpBridge = () => (window as unknown as { skynetDesktop?: HelpBridge }).skynetDesktop ?? {};
const readDetails = (bridge: HelpBridge) => Promise.resolve(bridge.helpDetails?.()).catch(() => null);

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
  const bridge = helpBridge();
  const [details, chat] = await Promise.all([
    readDetails(bridge),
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

/**
 * The engine's own first message for a chat that looks for the cause of a problem. It writes its files for that
 * chat and gets its public source code. Null when no engine runs here; it throws when the engine could not do it.
 */
export async function engineHelpPrompt(): Promise<string | null> {
  const details = await readDetails(helpBridge());
  const version = details?.version.trim().slice(0, MAX_FACT);
  const os = details?.system.trim().slice(0, MAX_FACT);
  if (!version || !os) return null;
  try {
    return (await engineCall<{ prompt: string }>("triage", "prepare", { version, os })).prompt;
  } catch (error) {
    if (error instanceof EngineError && error.code === "disconnected") return null;
    throw error;
  }
}

/** The user's words with the chosen items under them, as one message. `first` is the engine's own text before them. */
export function helpPrompt(message: string, items: HelpAttachment[], first: string | null): string {
  return [
    ...(first ? [first] : []),
    msg("ask_for_help.agent_prompt"),
    message,
    ...items.map((item) => `--- ${item.label} ---\n${item.content}`),
  ].join("\n\n");
}
