import * as React from "react";

import { engineWatch } from "@/features/local-engine";
import type { MovedChatProblem, MovedChatState } from "@/features/local-engine/types";

const PROBLEMS: readonly unknown[] = ["offline", "not_linked", "gone", "old_app"] satisfies MovedChatProblem[];

export interface MovedChat {
  state: MovedChatState | null;
  problem: MovedChatProblem | "unknown" | null;
  retry: () => void;
}

/** Follows a chat on the computer that it moved to, while `open`. */
export function useMovedChat(chatId: string, open: boolean): MovedChat {
  const [state, setState] = React.useState<MovedChatState | null>(null);
  const [problem, setProblem] = React.useState<MovedChat["problem"]>(null);
  const [attempt, setAttempt] = React.useState(0);
  React.useEffect(() => {
    if (!open) return;
    setState(null);
    setProblem(null);
    return engineWatch<MovedChatState>(
      "movedChat",
      "watch",
      [chatId],
      (next) => {
        setState(next);
        setProblem(null);
      },
      ({ code, reason }) => {
        if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
        setProblem(PROBLEMS.includes(reason) ? (reason as MovedChatProblem) : "unknown");
      },
    );
  }, [chatId, open, attempt]);
  return { state, problem, retry: () => setAttempt((count) => count + 1) };
}
