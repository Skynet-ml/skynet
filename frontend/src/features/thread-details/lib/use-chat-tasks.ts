import * as React from "react";

import { engineWatch } from "@/features/local-engine";
import type { ChatStreamEvents, ChatStreamFrame } from "@/features/local-engine/chat-stream";
import type { ChatUpdate } from "@/features/local-engine/types";

type Steps = ChatStreamEvents["todo_update"]["steps"];

/** The steps that a frame carries, or null when it has no to-do list. */
function stepsOf(frame: ChatStreamFrame): Steps | null {
  return frame.event === "todo_update" ? frame.data.steps : null;
}

/** The agent's newest to-do list after one update of the chat. */
export function nextTasks(now: Steps, update: ChatUpdate): Steps {
  if (update.type === "frame") return stepsOf(update.frame) ?? now;
  if (update.type !== "snapshot") return now;
  // A long chat loads its newest turns only, so an older list is not known here.
  const frames = update.snapshot.messages.flatMap((message) => message.frames);
  for (const frame of frames.toReversed()) {
    const steps = stepsOf(frame);
    if (steps) return steps;
  }
  return [];
}

/** Follow the agent's to-do list of a chat while the component shows. */
export function useChatTasks(chatId: string) {
  const [steps, setSteps] = React.useState<Steps>([]);
  const [failed, setFailed] = React.useState(false);
  const [attempt, retry] = React.useReducer((count: number) => count + 1, 0);
  React.useEffect(() => {
    setFailed(false);
    return engineWatch<ChatUpdate>(
      "stream",
      "open",
      [chatId],
      (update) => {
        if (update.type === "error") setFailed(true);
        else setSteps((now) => nextTasks(now, update));
      },
      (error) => {
        const off = error.reason === "off" || error.reason === "failed";
        // A lost connection opens again by itself.
        if (error.code === "disconnected" && !off) return;
        setSteps([]);
        setFailed(true);
      },
    );
  }, [chatId, attempt]);
  return { steps, failed, retry };
}
