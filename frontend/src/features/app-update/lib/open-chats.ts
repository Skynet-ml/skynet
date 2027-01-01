import {
  engineSummary,
  followEngineChats,
  knownEngineChats,
} from "@/features/local-engine/chats";
import { apiUrl, fetchWithAuthRetry } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import type { OpenChat } from "../types";

interface ChatRow {
  id: string;
  title?: string | null;
  activity?: unknown;
}

/**
 * The chats of this computer that a restart interrupts, or null when they cannot be read.
 * It asks the local server also while the header shows the web: a restart does not stop a web chat.
 */
export async function readOpenChats(): Promise<OpenChat[] | null> {
  followEngineChats();
  let rows: ChatRow[];
  try {
    const response = await fetchWithAuthRetry(
      apiUrl("/agent/conversations?previews=false", "local"),
      { method: "GET" },
    );
    if (!response.ok) return null;
    rows = (await response.json()) as ChatRow[];
  } catch {
    return null;
  }
  // The engine knows the state of its own chats, so its row wins.
  const all = new Map(rows.map((row) => [row.id, row]));
  for (const chat of knownEngineChats()) all.set(chat.id, engineSummary(chat));
  return [...all.values()].flatMap((row) =>
    row.activity === "working" || row.activity === "waiting"
      ? [
          {
            id: row.id,
            title:
              row.title?.trim() ||
              msg("auto.features.agent.panel.components.conversationdrawer.untitled"),
            state: row.activity === "working" ? ("works" as const) : ("waits" as const),
          },
        ]
      : [],
  );
}
