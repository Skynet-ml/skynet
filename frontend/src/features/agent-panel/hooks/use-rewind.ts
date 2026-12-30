"use client";

import * as React from "react";
import { toast } from "react-toastify";

import type { RewindPlan } from "@/features/local-engine/chats";
import { msg } from "@/shared/lib/messages";
import type { AgentMessage } from "@/shared/ui/agent/types";

import { previewRewind, rewindConversation } from "../lib/conversation-api";
import { returnMessage, type MessageReturn } from "./return-message";
import type { GeneralistAgentState } from "./use-generalist-agent";

interface UseRewindArgs extends MessageReturn {
  agent: Pick<GeneralistAgentState, "conversationId" | "sessionKey" | "messages" | "cutMessages">;
  /** A turn runs or waits, so no rewind starts. */
  busy: boolean;
}

/** The message that the dialog asks about. */
interface Asked {
  index: number;
  message: AgentMessage;
  sessionKey: string;
  conversationId: string | null;
  /** The user turns that stay; null when the server has no copy of the message. */
  userTurns: number | null;
  /** The rewind can undo the CLI's file changes too. */
  files: boolean;
  /** What changes in a local engine chat. */
  plan?: RewindPlan;
  /** The files changed after the user confirmed, so the dialog asks again. */
  again?: boolean;
}

/**
 * "Edit from here": take a sent message and all after it out of the chat, and put the message back
 * in the composer. The server commits at once, so the turns leave the screen only after it answers.
 */
export function useRewind(args: UseRewindArgs) {
  const { agent, busy } = args;
  const { sessionKey, conversationId } = agent;
  // Stays after the dialog closes, so its text does not change while it fades out.
  const [asked, setAsked] = React.useState<Asked | null>(null);
  const [open, setOpen] = React.useState(false);
  const [checking, setChecking] = React.useState(false);
  // The chat that rewinds. It can be off screen, and its session key changes when it opens again.
  const [running, setRunning] = React.useState<string | null>(null);
  const [focusKey, setFocusKey] = React.useState(0);
  // A second click can come before the next render.
  const workRef = React.useRef(false);
  const liveRef = React.useRef(args);
  React.useLayoutEffect(() => {
    liveRef.current = args;
  });

  /** The asked message is still in the chat on screen, and no turn runs there. */
  const isCurrent = (ask: Asked) => {
    const live = liveRef.current;
    return (
      live.agent.sessionKey === ask.sessionKey &&
      !live.busy &&
      live.agent.messages[ask.index]?.content === ask.message.content
    );
  };

  const rewind = async (index: number) => {
    const message = agent.messages[index];
    if (!message || busy || workRef.current) return;
    const ask: Asked = {
      index,
      message,
      sessionKey,
      conversationId,
      userTurns:
        message.unsent || !conversationId
          ? null
          : agent.messages.slice(0, index).filter((m) => m.role === "user" && !m.unsent).length,
      files: false,
    };
    if (ask.userTurns === null || !conversationId) {
      setAsked(ask);
      setOpen(true);
      return;
    }
    workRef.current = true;
    setChecking(true);
    const can = await previewRewind(conversationId, ask.userTurns);
    workRef.current = false;
    setChecking(false);
    if (!isCurrent(ask)) return;
    if ("error" in can) toast.error(msg(can.error));
    else if (!can.conversation) toast.error(msg("agent.rewind.unsupported"));
    else {
      setAsked({ ...ask, files: can.files, plan: can.plan });
      setOpen(true);
    }
  };

  const confirm = async (restoreFiles: boolean) => {
    setOpen(false);
    if (!open || !asked || workRef.current || !isCurrent(asked)) return;
    // The draft and its comments of this chat, also when the user opens another one during the call.
    const { drafts } = args;
    const { draftId } = drafts;
    if (asked.userTurns !== null && asked.conversationId) {
      workRef.current = true;
      setRunning(asked.conversationId);
      const { conversationId: chat, userTurns, plan } = asked;
      const error = await rewindConversation(chat, userTurns, restoreFiles, plan);
      const next = error === "look_again" ? await previewRewind(chat, userTurns) : null;
      workRef.current = false;
      setRunning(null);
      if (next) {
        if ("error" in next) toast.error(msg(next.error));
        else if (isCurrent(asked)) {
          setAsked({ ...asked, files: next.files, plan: next.plan, again: true });
          setOpen(true);
        }
        return;
      }
      if (error === "files_left") toast.warning(msg("local_engine.rewind.files_left"));
      else if (error && error !== "look_again") {
        toast.error(msg(error));
        return;
      }
    }
    agent.cutMessages(asked, asked.index);
    // The user deleted the chat during the call.
    if (!drafts.hasDraft(draftId)) return;
    returnMessage(args, asked.message);
    if (liveRef.current.drafts.draftId === draftId) setFocusKey((key) => key + 1);
  };

  return {
    rewind,
    /** Any rewind is under way, so no other one starts. */
    working: checking || running !== null,
    /** The chat on screen rewinds now. */
    rewinding: running !== null && running === conversationId,
    dialog: {
      open: open && asked?.sessionKey === sessionKey,
      files: asked?.files ?? false,
      plan: asked?.plan,
      again: asked?.again,
      onConfirm: (restoreFiles: boolean) => void confirm(restoreFiles),
      onClose: () => setOpen(false),
    },
    focusKey,
  };
}
