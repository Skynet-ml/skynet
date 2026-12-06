// The chat pane's saved tabs (SKY-1150): the conversation GET and PATCH carry
// `pane_tabs` (SKY-1148). Both calls are best effort, like the rest of the
// conversation client: a failure keeps the tabs on screen and saves nothing.

import { apiUrl, fetchWithAuthRetry, hostedRunsAvailable } from "@/shared/lib/api";
import { parseSourceKey } from "@/shared/lib/api-route";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

/** The URL of one conversation, on the source its key names. */
function conversationUrl(chatKey: string): string {
  const { source, id } = parseSourceKey(chatKey);
  const path = `/agent/conversations/${encodeURIComponent(id)}`;
  return source === "hosted" ? apiUrl(path, "hosted") : `${getRuntimeEnv().apiUrl}${path}`;
}

// An unlinked Mac would send a web id to the local backend.
const reachable = (chatKey: string) =>
  parseSourceKey(chatKey).source !== "hosted" || hostedRunsAvailable();

/**
 * Load a chat's saved pane tabs.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   signal: Aborts the request.
 *
 * Returns:
 *   The raw `pane_tabs` value, undefined when the chat has none; null when the load failed.
 */
export async function loadPaneTabs(
  chatKey: string,
  signal?: AbortSignal,
): Promise<{ paneTabs: unknown } | null> {
  if (!reachable(chatKey)) return null;
  try {
    const res = await fetchWithAuthRetry(conversationUrl(chatKey), { method: "GET", signal });
    if (!res.ok) return null;
    const raw = (await res.json()) as { pane_tabs?: unknown };
    return { paneTabs: raw.pane_tabs };
  } catch {
    return null;
  }
}

/**
 * Save a chat's pane tabs.
 *
 * Args:
 *   chatKey: The chat's source key.
 *   paneTabs: The tabs in their saved shape.
 *
 * Returns:
 *   True when the server saved them.
 */
export async function savePaneTabs(chatKey: string, paneTabs: unknown): Promise<boolean> {
  if (!reachable(chatKey)) return false;
  try {
    const res = await fetchWithAuthRetry(conversationUrl(chatKey), {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pane_tabs: paneTabs }),
    });
    return res.ok;
  } catch {
    return false;
  }
}
