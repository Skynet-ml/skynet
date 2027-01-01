"use client";

import * as React from "react";
import { engineCall, isEngineChat, keepEngineWatch, watchEngineChats } from "@/features/local-engine";
import { pairedMay } from "@/shared/lib/paired-may";

interface EngineSuggestion {
  readonly turnId: string;
  readonly text: string;
}

const noSubscription = () => () => {};

/**
 * The next message that the CLI of the last turn suggests, on that turn's account. `inEngine` says whether
 * the engine runs this chat; `text` is empty while the CLI suggests nothing. The engine asks the CLIs only
 * while `on`, because a suggestion uses the plan of the account.
 */
export function useEngineSuggestion(chatId: string | null, on: boolean): { inEngine: boolean; text: string } {
  const engineChat = React.useSyncExternalStore(
    chatId ? watchEngineChats : noSubscription,
    () => isEngineChat(chatId),
    () => false,
  );
  const inEngine = on && engineChat;
  React.useEffect(() => {
    // The hint is optional, so a failed change shows nothing.
    if (engineChat && pairedMay("POST /local/engine/v1/suggestions/enabled")) engineCall("suggestions", "enabled", on).catch(() => {});
  }, [engineChat, on]);
  const [held, setHeld] = React.useState<{ chatId: string; text: string } | null>(null);
  React.useEffect(() => {
    if (!inEngine || !chatId) return;
    return keepEngineWatch<EngineSuggestion | null>(
      "suggestions",
      "watch",
      [chatId],
      (value) => setHeld({ chatId, text: value?.text ?? "" }),
      // The hint is optional; without it the present way runs.
      () => setHeld(null),
    );
  }, [inEngine, chatId]);
  return { inEngine, text: inEngine && held?.chatId === chatId ? held.text : "" };
}
