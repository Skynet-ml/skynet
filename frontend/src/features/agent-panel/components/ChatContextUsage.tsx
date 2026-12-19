"use client";

import * as React from "react";

import { ContextMeter } from "@/shared/ui/agent/context-meter";
import type { AgentMessage } from "@/shared/ui/agent/types";

import { DEFAULT_CONTEXT_WINDOW, contextTokens, meterUsage } from "../lib/session-stats";
import type { ContextUsage } from "../lib/types";

/**
 * The composer's context usage: about how many tokens the next turn sends,
 * against the model's window. The window is the catalog's `max_input_tokens`
 * for the chat's model, or the backend's default without it. A local CLI's
 * own report, when it gives one, replaces the estimate.
 */
export function ChatContextUsage({
  messages,
  contextWindow,
  streaming = false,
  cliUsage = null,
}: {
  messages: readonly AgentMessage[];
  contextWindow: number | null;
  streaming?: boolean;
  cliUsage?: ContextUsage | null;
}) {
  const window = contextWindow && contextWindow > 0 ? contextWindow : DEFAULT_CONTEXT_WINDOW;
  // Each streamed token makes a new `messages`, and the count stringifies every
  // tool result. Hold the count of the last settled list until the turn ends.
  const [settled, setSettled] = React.useState(messages);
  if (!streaming && settled !== messages) setSettled(messages);
  const meter = React.useMemo(
    () => meterUsage(() => contextTokens(settled, window), window, cliUsage),
    [settled, window, cliUsage],
  );
  return <ContextMeter used={meter.used} window={meter.window} breakdown={cliUsage} />;
}
