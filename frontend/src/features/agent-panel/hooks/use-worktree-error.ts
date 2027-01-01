"use client";

import * as React from "react";
import { toast } from "react-toastify";

import type { AgentMessage } from "@/shared/ui/agent/types";

import { isWorktreeError } from "../lib/worktrees";
import { returnMessage, type MessageReturn } from "./return-message";
import type { GeneralistAgentState } from "./use-generalist-agent";

interface UseWorktreeErrorArgs extends MessageReturn {
  agent: Pick<
    GeneralistAgentState,
    "conversationId" | "sessionKey" | "messages" | "error" | "errorCode" | "cutMessages"
  >;
  /** A turn runs or waits in the chat on screen. */
  busy: boolean;
  /** Leave the failed chat for a blank one that keeps the project and the picks. */
  onNewChat: () => void;
}

/**
 * Give the user's message back when a turn ends because its worktree is not usable.
 *
 * The server removes a chat whose first turn fails this way, so the message goes to a new chat,
 * where the user can choose the worktree again. A chat with earlier turns stays on screen.
 *
 * Returns:
 *   The error of the chat on screen, or null. It stays until the next turn starts.
 */
export function useWorktreeError(args: UseWorktreeErrorArgs): string | null {
  const { agent, busy } = args;
  const [kept, setKept] = React.useState<{ sessionKey: string; error: string } | null>(null);
  const [moving, setMoving] = React.useState<AgentMessage | null>(null);
  const failed = agent.error && isWorktreeError(agent.errorCode) ? agent.error : null;
  const liveRef = React.useRef(args);
  React.useLayoutEffect(() => {
    liveRef.current = args;
  });
  React.useEffect(() => {
    if (!failed) return;
    const { agent: chat, onNewChat } = liveRef.current;
    const index = chat.messages.findLastIndex((m) => m.role === "user");
    const message = chat.messages[index];
    if (!message) return;
    if (chat.messages.slice(0, index).some((m) => m.role === "user")) {
      setKept({ sessionKey: chat.sessionKey, error: failed });
      returnMessage(liveRef.current, message);
      chat.cutMessages(chat, index);
      return;
    }
    toast.error(failed);
    setMoving(message);
    onNewChat();
  }, [failed]);
  // The blank chat has its own draft, which is on screen only after the move renders.
  const moved = moving !== null && agent.conversationId === null && agent.messages.length === 0;
  React.useEffect(() => {
    if (!moved || !moving) return;
    returnMessage(liveRef.current, moving);
    setMoving(null);
  }, [moved, moving]);
  React.useEffect(() => {
    if (busy) setKept(null);
  }, [busy]);
  return kept && !busy && kept.sessionKey === agent.sessionKey ? kept.error : null;
}
