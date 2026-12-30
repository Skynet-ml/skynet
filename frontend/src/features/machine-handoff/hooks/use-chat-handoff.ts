import * as React from "react";

import { engineWatch } from "@/features/local-engine";
import { isKnownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { HandoffState } from "@/features/local-engine/types";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { failureText } from "../text";
import type { Handoff } from "../types";

function toHandoff(state: HandoffState): Handoff {
  const machine = state.computer;
  if (state.phase === "moving") return { phase: "moving", machine, startedAt: state.startedAt };
  if (state.phase === "failed") return { phase: "failed", machine, reason: failureText(state.reason) };
  return { phase: state.phase, machine };
}

/** The move of a chat, or null. Only a chat of the local engine can move. */
export function useChatHandoff(chatId: string | null): Handoff | null {
  const movable = React.useSyncExternalStore(
    onEngineChats,
    () => isLocalMode() && isKnownEngineChat(chatId),
    () => false,
  );
  const [shown, setShown] = React.useState<{ chatId: string; state: HandoffState | null } | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const [ended, setEnded] = React.useState(false);

  React.useEffect(() => {
    if (!movable || !chatId) return;
    return engineWatch<HandoffState | null>(
      "handoff",
      "watch",
      [chatId],
      (state) => setShown({ chatId, state }),
      (error) => {
        if (error.code === "disconnected" && error.reason !== "off" && error.reason !== "failed") return;
        // This watch does not come back by itself.
        setShown(null);
        setEnded(true);
      },
    );
  }, [movable, chatId, attempt]);

  // A new chat list says that the engine runs again.
  React.useEffect(() => {
    if (!ended) return;
    return onEngineChats(() => {
      setEnded(false);
      setAttempt((count) => count + 1);
    });
  }, [ended]);

  return movable && shown?.chatId === chatId && shown.state ? toHandoff(shown.state) : null;
}
