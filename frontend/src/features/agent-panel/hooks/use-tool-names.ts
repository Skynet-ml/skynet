import * as React from "react";

import type { ToolNameLookup } from "@/shared/ui/agent/tool-names";

import { knownTools, subscribeKnownTools, withTools } from "../lib/known-tools";
import { toolInText } from "../lib/tool-meta";

/**
 * The lookup that draws tool names in one chat's text.
 *
 * Args:
 *   messages: The chat's messages. Their calls count as its tools, so a chat that no agent
 *     named its tools for (an old one, a docs answer) still shows the tools it used.
 *   chatId: The chat, when it comes from the chat API.
 *
 * Returns:
 *   The lookup; a new one only when the chat gets a new tool, so the text on screen draws again.
 */
export function useToolNames(
  messages: ReadonlyArray<{ toolCalls?: ReadonlyArray<{ tool: string }> }> | undefined,
  chatId: string | null = null,
): ToolNameLookup {
  const snapshot = () => knownTools(chatId);
  const noted = React.useSyncExternalStore(subscribeKnownTools, snapshot, snapshot);
  // One string, so the streamed text of a reply, which replaces the messages, changes nothing here.
  const called = React.useMemo(
    () =>
      [...new Set(messages?.flatMap((m) => m.toolCalls?.map((call) => call.tool) ?? []))].join(
        "\n",
      ),
    [messages],
  );
  const known = React.useMemo(() => withTools(noted, called.split("\n")), [noted, called]);
  return React.useCallback((name, marked) => toolInText(name, marked, known), [known]);
}
